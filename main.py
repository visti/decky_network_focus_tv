"""TV Focus - pull the LG TV to the Deck's HDMI input.

The Deck cannot do this over HDMI-CEC: it outputs DisplayPort over USB-C and the
dock's DP->HDMI converter never drives the CEC line, so the TV sees no CEC device
on that port at all. We drive the TV over the network (webOS SSAP) instead.

The heavy lifting is done by bscpylgtv installed in a venv under /home, outside
the immutable SteamOS rootfs. We shell out to it rather than importing it so the
plugin does not depend on Decky's Python matching the venv's.
"""

# Decky runs plugins in a frozen PyInstaller sandbox with a trimmed stdlib: it
# has no `xml`, and anything beyond the basics is a gamble. Keep the imports here
# to what is known to exist, and push heavier work into discover.py, which runs
# under the full system Python as a subprocess.
import ast
import asyncio
import json
import os
import socket
import time

import decky

PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))
LGTV_CLI = os.path.join(PLUGIN_DIR, "lgtv_cli.py")
DISCOVER = os.path.join(PLUGIN_DIR, "discover.py")

# Where this plugin's own pairing key lives. Older installs kept it beside a
# hand-built venv; _migrate_keyfile() moves that across on first run.
LEGACY_KEYFILE = os.path.expanduser("~/.local/opt/lgtv/keys.sqlite")

DEFAULTS = {
    # Empty by design: the TV is found via discover_tvs() from the panel, so the
    # plugin carries no assumptions about anyone's network.
    "tv_ip": "",
    "tv_mac": "",
    "tv_name": "",
    "input_id": "HDMI_1",
    "auto_on_dock": True,
    # The Steam/guide button (GAMEPAD_BUTTON_GUIDE=34) is consumed by Steam and
    # never reaches plugin input listeners -- verified empirically against the
    # live Steam UI. The rear grips do come through, so the trigger is a chord of
    # two of them held together. Values are Steam gamepad button codes:
    # L4=32, R4=33, L5=44, R5=45.
    "chord_enabled": True,
    "chord": "32+33",
    "hold_ms": 1000,
    "poll_seconds": 2,
    "auto_on_resume": True,
}

# Suspend accounting is exact (see _suspend_seconds), so this only needs to clear
# scheduling jitter, which is milliseconds. A real Deck sleep is comfortably above
# it -- an 8-second nap counts.
SUSPEND_THRESHOLD_SECONDS = 3


class Plugin:
    # ---------- helpers ----------

    def _settings_path(self) -> str:
        return os.path.join(decky.DECKY_PLUGIN_SETTINGS_DIR, "settings.json")

    def _keyfile(self) -> str:
        return os.path.join(decky.DECKY_PLUGIN_SETTINGS_DIR, "keys.sqlite")

    def _migrate_keyfile(self) -> None:
        """Carry a pairing key over from the pre-vendored layout, so upgrading
        does not force the user through the TV's pairing prompt again."""
        target = self._keyfile()
        if os.path.exists(target) or not os.path.exists(LEGACY_KEYFILE):
            return
        try:
            os.makedirs(decky.DECKY_PLUGIN_SETTINGS_DIR, exist_ok=True)
            with open(LEGACY_KEYFILE, "rb") as src, open(target, "wb") as dst:
                dst.write(src.read())
            decky.logger.info(f"migrated pairing key from {LEGACY_KEYFILE}")
        except Exception as exc:
            decky.logger.warning(f"could not migrate pairing key: {exc}")

    @staticmethod
    def _find_connector() -> str:
        """The external DisplayPort connector's status file.

        Enumerated rather than hardcoded: which card/connector the dock lands on
        varies between docks and hardware revisions. eDP is the internal panel and
        is always skipped.
        """
        root = "/sys/class/drm"
        try:
            cards = sorted(d for d in os.listdir(root) if d.startswith("card"))
        except OSError:
            return ""

        for card in cards:
            card_path = os.path.join(root, card)
            try:
                entries = sorted(os.listdir(card_path))
            except OSError:
                continue
            for entry in entries:
                if "-DP-" not in entry or "eDP" in entry:
                    continue
                status = os.path.join(card_path, entry, "status")
                if os.path.exists(status):
                    return status
        return ""

    def _load(self) -> dict:
        cfg = dict(DEFAULTS)
        try:
            with open(self._settings_path()) as fh:
                cfg.update(json.load(fh))
        except FileNotFoundError:
            pass
        except Exception as exc:
            decky.logger.warning(f"could not read settings, using defaults: {exc}")
        return cfg

    @staticmethod
    def _clean_env() -> dict:
        """Strip Decky's PyInstaller bundle out of the child's linker paths.

        Decky Loader ships as a PyInstaller binary and exports LD_LIBRARY_PATH
        pointing at its own _MEIxxxx extraction dir. A child process inheriting
        that picks up Decky's bundled libcrypto, which is older than what the
        system Python's _ssl needs, and dies with:
            ImportError: libcrypto.so.3: version `OPENSSL_3.3.0' not found
        Observed on this Deck: LD_LIBRARY_PATH=/tmp/_MEIxxxxxx with no *_ORIG
        counterpart, so the correct action is to drop the variable entirely and
        let the child fall back to the normal system linker paths. The _ORIG
        restore is kept because some PyInstaller versions do set it.
        """
        env = dict(os.environ)
        for var in ("LD_LIBRARY_PATH", "LD_PRELOAD"):
            original = env.pop(f"{var}_ORIG", None)
            if original:
                env[var] = original
            else:
                env.pop(var, None)
        # Bundle-internal markers; harmless to a venv script but keep the child
        # environment free of anything pointing back into the _MEI dir.
        for var in [k for k in env if k.startswith("_PYI_")]:
            env.pop(var, None)
        return env

    async def _run_tv(self, *args, timeout: float = 15.0):
        """Invoke bscpylgtvcommand. Returns (ok, stdout_text)."""
        if not os.path.exists(LGTV_CLI):
            return False, f"lgtv_cli.py missing from {PLUGIN_DIR}"

        if not self.cfg.get("tv_ip"):
            return False, "no TV selected yet - scan for one in the TV Focus panel"

        cmd = ["python3", LGTV_CLI, "-p", self._keyfile(), self.cfg["tv_ip"], *args]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                env=self._clean_env(),
            )
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            # The TV is off or dropped off the network mid-call.
            try:
                proc.kill()
            except Exception:
                pass
            return False, "timed out talking to the TV"
        except Exception as exc:
            return False, str(exc)

        text = out.decode(errors="replace").strip()
        return proc.returncode == 0, text

    def _wake(self) -> None:
        """Magic packet. Needs Quick Start+ on the TV or the panel ignores it."""
        mac = self.cfg.get("tv_mac", "").replace(":", "").replace("-", "")
        if len(mac) != 12:
            decky.logger.info("no MAC known for this TV, skipping wake-on-LAN")
            return
        pkt = b"\xff" * 6 + bytes.fromhex(mac) * 16
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        try:
            for port in (9, 7):
                sock.sendto(pkt, ("255.255.255.255", port))
        finally:
            sock.close()

    async def _tv_reachable(self) -> bool:
        try:
            fut = asyncio.open_connection(self.cfg["tv_ip"], 3001)
            reader, writer = await asyncio.wait_for(fut, timeout=2)
            writer.close()
            return True
        except Exception:
            return False

    # ---------- discovery ----------

    async def discover_tvs(self) -> dict:
        """Find webOS TVs on the LAN.

        Delegated to discover.py under the system Python: the sandbox we run in
        lacks the stdlib modules this needs. Combines an SSDP search (fast, gives
        friendly names, but lost on multicast-unfriendly networks) with a sweep of
        the SSAP port (slower, reliable).
        """
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "discover.py")
        if not os.path.exists(script):
            return {"ok": False, "error": "discover.py missing", "tvs": []}

        try:
            proc = await asyncio.create_subprocess_exec(
                "python3", script,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=self._clean_env(),
            )
            out, err = await asyncio.wait_for(proc.communicate(), timeout=60)
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except Exception:
                pass
            return {"ok": False, "error": "discovery timed out", "tvs": []}
        except Exception as exc:
            return {"ok": False, "error": str(exc), "tvs": []}

        text = out.decode(errors="replace").strip()
        if not text:
            detail = err.decode(errors="replace").strip()[:200]
            return {"ok": False, "error": f"no output from discover.py: {detail}", "tvs": []}

        try:
            result = json.loads(text)
        except Exception as exc:
            return {"ok": False, "error": f"bad output from discover.py: {exc}", "tvs": []}

        decky.logger.info(f"discovery found {len(result.get('tvs', []))} TV(s)")
        return result

    async def pair(self, ip: str) -> dict:
        """Connect once so the TV shows its pairing prompt and we store the key.

        Uses a read-only call so nothing changes on screen if already paired.
        """
        previous = self.cfg.get("tv_ip", "")
        self.cfg["tv_ip"] = ip
        try:
            ok, text = await self._run_tv("get_current_app", timeout=45.0)
        finally:
            if not ok:
                self.cfg["tv_ip"] = previous

        if ok:
            decky.logger.info(f"paired with {ip}")
            return {"ok": True, "detail": text}
        decky.logger.warning(f"pairing with {ip} failed: {text}")
        return {"ok": False, "error": text}

    async def select_tv(self, ip: str, mac: str = "", name: str = "") -> dict:
        return await self.set_settings({"tv_ip": ip, "tv_mac": mac, "tv_name": name})

    # ---------- callable from the frontend ----------

    async def switch_input(self, input_id: str = "", reason: str = "unspecified") -> dict:
        target = input_id or self.cfg["input_id"]
        decky.logger.info(f"switch requested: {target} (trigger: {reason})")

        if not self.cfg.get("tv_ip"):
            return {"ok": False, "error": "No TV selected. Scan for one in the TV Focus panel."}

        if not await self._tv_reachable():
            decky.logger.info("TV not reachable, sending wake-on-LAN")
            self._wake()
            for _ in range(20):
                await asyncio.sleep(1)
                if await self._tv_reachable():
                    break
            else:
                return {"ok": False, "error": "TV did not come online"}

        ok, text = await self._run_tv("set_input", target)
        decky.logger.info(f"set_input {target}: ok={ok} {text}")
        return {"ok": ok, "input": target, "detail": text}

    async def get_inputs(self) -> dict:
        ok, text = await self._run_tv("get_inputs")
        if not ok:
            return {"ok": False, "error": text, "inputs": []}
        try:
            # bscpylgtv prints a Python repr, not JSON.
            raw = ast.literal_eval(text)
            inputs = [
                {
                    "id": i.get("id"),
                    "label": i.get("label"),
                    "connected": bool(i.get("connected")),
                }
                for i in raw
            ]
            return {"ok": True, "inputs": inputs}
        except Exception as exc:
            return {"ok": False, "error": f"could not parse inputs: {exc}", "inputs": []}

    async def get_current_input(self) -> dict:
        ok, text = await self._run_tv("get_current_app")
        if not ok:
            return {"ok": False, "error": text, "app": ""}
        return {"ok": True, "app": text.strip().strip("'\"")}

    async def get_settings(self) -> dict:
        return self.cfg

    async def set_settings(self, patch: dict) -> dict:
        self.cfg.update(patch or {})
        os.makedirs(decky.DECKY_PLUGIN_SETTINGS_DIR, exist_ok=True)
        with open(self._settings_path(), "w") as fh:
            json.dump(self.cfg, fh, indent=2)
        decky.logger.info(f"settings updated: {patch}")
        return self.cfg

    async def get_status(self) -> dict:
        return {
            "docked": self._read_connector() == "connected",
            "backend_present": os.path.exists(LGTV_CLI),
            "paired": os.path.exists(self._keyfile()),
            "connector": self.connector,
        }

    # ---------- dock watcher ----------

    @staticmethod
    def _suspend_seconds() -> float:
        """Total time the system has spent suspended since boot.

        CLOCK_BOOTTIME counts suspended time, CLOCK_MONOTONIC does not, so their
        difference *is* the suspend total -- exact, and immune to NTP stepping the
        wall clock. Watching it change is a precise resume detector needing no
        Steam API. Falls back to the wall/monotonic offset, which moves the same
        way across a suspend but can also drift with clock corrections.
        """
        try:
            return time.clock_gettime(time.CLOCK_BOOTTIME) - time.clock_gettime(time.CLOCK_MONOTONIC)
        except (AttributeError, OSError):
            return time.time() - time.monotonic()

    def _read_connector(self) -> str:
        if not self.connector:
            return "unknown"
        try:
            with open(self.connector) as fh:
                return fh.read().strip()
        except Exception:
            return "unknown"

    async def _watch_dock(self):
        # Seed from the current state so we only fire on a real
        # disconnected->connected edge, not on plugin load while already docked.
        prev = self._read_connector()
        decky.logger.info(f"watcher started on {self.connector or '(no connector found)'}, currently '{prev}'")

        suspend_prev = self._suspend_seconds()

        while True:
            try:
                await asyncio.sleep(self.cfg.get("poll_seconds", 2))

                suspend_now = self._suspend_seconds()
                asleep_for = suspend_now - suspend_prev
                suspend_prev = suspend_now

                cur = self._read_connector()

                if asleep_for > SUSPEND_THRESHOLD_SECONDS:
                    decky.logger.info(f"resumed from sleep (~{int(asleep_for)}s)")
                    await decky.emit("resumed", int(asleep_for))
                    if self.cfg.get("auto_on_resume", True) and cur == "connected":
                        # Wi-Fi has to re-associate before the TV is reachable.
                        await asyncio.sleep(5)
                        await self.switch_input("", "resumed from sleep")
                    # Treat the post-resume state as the baseline so the dock
                    # branch below does not also fire for the same wake-up.
                    prev = cur
                    continue

                if cur == "connected" and prev != "connected":
                    decky.logger.info("dock connected")
                    await decky.emit("dock_changed", True)
                    if self.cfg.get("auto_on_dock", True):
                        # The DP link comes up before the dock's HDMI output has
                        # settled; without this the TV can ignore the change.
                        await asyncio.sleep(3)
                        await self.switch_input("", "dock connected")
                elif cur != "connected" and prev == "connected":
                    decky.logger.info("dock disconnected")
                    await decky.emit("dock_changed", False)

                prev = cur
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                decky.logger.error(f"dock watcher error: {exc}")

    # ---------- lifecycle ----------

    async def _main(self):
        self.loop = asyncio.get_event_loop()
        self.cfg = self._load()
        self.connector = self._find_connector()
        self._migrate_keyfile()
        decky.logger.info(
            f"TV Focus loaded, target {self.cfg['tv_ip'] or '(none)'} -> {self.cfg['input_id']}"
        )
        self._watcher = self.loop.create_task(self._watch_dock())

    async def _unload(self):
        task = getattr(self, "_watcher", None)
        if task:
            task.cancel()
        decky.logger.info("TV Focus unloaded")

    async def _uninstall(self):
        decky.logger.info("TV Focus uninstalled")
