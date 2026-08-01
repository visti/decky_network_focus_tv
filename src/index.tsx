import {
  ButtonItem,
  DropdownItem,
  PanelSection,
  PanelSectionRow,
  SliderField,
  ToggleField,
  staticClasses,
} from "@decky/ui";
import {
  addEventListener,
  removeEventListener,
  callable,
  definePlugin,
  toaster,
} from "@decky/api";
import { useEffect, useState } from "react";
import { FaTv } from "react-icons/fa";

// Steam gamepad button codes for the rear grips, from the Steam client's own
// enum. The Steam/guide button (34) is deliberately NOT used: Steam consumes it
// before plugin listeners see it, confirmed by probing the live UI -- a guide
// press delivers no input message at all. The rear grips do deliver.
const BUTTONS: Record<number, string> = { 32: "L4", 33: "R4", 44: "L5", 45: "R5" };

const CHORD_PRESETS = [
  { data: "32+33", label: "L4 + R4" },
  { data: "44+45", label: "L5 + R5" },
  { data: "32+44", label: "L4 + L5" },
  { data: "33+45", label: "R4 + R5" },
];

const parseChord = (s: string): number[] =>
  s.split("+").map((n) => parseInt(n, 10)).filter((n) => !isNaN(n));

const chordLabel = (s: string): string =>
  parseChord(s).map((b) => BUTTONS[b] ?? `btn${b}`).join(" + ");

interface Settings {
  tv_ip: string;
  tv_mac: string;
  tv_name: string;
  input_id: string;
  auto_on_dock: boolean;
  auto_on_resume: boolean;
  chord_enabled: boolean;
  chord: string;
  hold_ms: number;
  poll_seconds: number;
}

interface TvInput {
  id: string;
  label: string;
  connected: boolean;
}

interface DiscoveredTv {
  ip: string;
  name: string;
  mac: string;
}

const switchInput = callable<[input_id: string, reason: string], { ok: boolean; input?: string; detail?: string; error?: string }>("switch_input");
const getInputs = callable<[], { ok: boolean; inputs: TvInput[]; error?: string }>("get_inputs");
const getCurrentInput = callable<[], { ok: boolean; app: string; error?: string }>("get_current_input");
const getSettings = callable<[], Settings>("get_settings");
const setSettings = callable<[patch: Partial<Settings>], Settings>("set_settings");
const getStatus = callable<[], { docked: boolean; backend_present: boolean; paired: boolean }>("get_status");
const discoverTvs = callable<[], { ok: boolean; tvs: DiscoveredTv[] }>("discover_tvs");
const pairTv = callable<[ip: string], { ok: boolean; detail?: string; error?: string }>("pair");
const selectTv = callable<[ip: string, mac: string, name: string], Settings>("select_tv");

// Shared with the controller hook registered at plugin load, so the hook always
// sees the live values without needing the QAM panel to be mounted.
const live = {
  chordEnabled: true,
  chord: [32, 33],
  holdMs: 1000,
  inputId: "HDMI_1",
};

const applyLive = (s: Settings) => {
  live.chordEnabled = s.chord_enabled;
  live.chord = parseChord(s.chord);
  live.holdMs = s.hold_ms;
  live.inputId = s.input_id;
};

async function fireSwitch(reason: string) {
  const res = await switchInput("", reason);
  if (res.ok) {
    toaster.toast({ title: "TV Focus", body: `Switched to ${res.input} (${reason})` });
  } else {
    toaster.toast({ title: "TV Focus failed", body: res.error ?? res.detail ?? "unknown error" });
  }
}

function Content() {
  const [settings, setLocalSettings] = useState<Settings | undefined>();
  const [inputs, setInputs] = useState<TvInput[]>([]);
  const [current, setCurrent] = useState<string>("…");
  const [docked, setDocked] = useState<boolean | undefined>();
  const [busy, setBusy] = useState(false);
  const [found, setFound] = useState<DiscoveredTv[] | undefined>();
  const [scanning, setScanning] = useState(false);
  const [pairing, setPairing] = useState(false);
  const [notice, setNotice] = useState<string>("");

  const refresh = async () => {
    const [s, st] = await Promise.all([getSettings(), getStatus()]);
    setLocalSettings(s);
    applyLive(s);
    setDocked(st.docked);

    if (!s.tv_ip) {
      setCurrent("no TV selected");
      setInputs([]);
      return;
    }

    const cur = await getCurrentInput();
    setCurrent(cur.ok ? cur.app : "unreachable");
    const inp = await getInputs();
    if (inp.ok) setInputs(inp.inputs);
  };

  const onScan = async () => {
    setScanning(true);
    setNotice("Scanning the network…");
    try {
      const res = await discoverTvs();
      setFound(res.tvs);
      setNotice(
        res.tvs.length
          ? `Found ${res.tvs.length} TV${res.tvs.length === 1 ? "" : "s"}.`
          : "No webOS TVs found. Check the TV is on and on this network.",
      );
    } catch (e) {
      setNotice(`Scan failed: ${e}`);
    } finally {
      setScanning(false);
    }
  };

  const onPick = async (tv: DiscoveredTv) => {
    setPairing(true);
    setNotice(`Connecting to ${tv.name} — accept the prompt on the TV…`);
    try {
      await selectTv(tv.ip, tv.mac, tv.name);
      const res = await pairTv(tv.ip);
      if (res.ok) {
        setNotice(`Paired with ${tv.name}.`);
        await refresh();
      } else {
        setNotice(`Pairing failed: ${res.error ?? "unknown error"}`);
      }
    } finally {
      setPairing(false);
    }
  };

  useEffect(() => {
    refresh();
  }, []);

  const patch = async (p: Partial<Settings>) => {
    const updated = await setSettings(p);
    setLocalSettings(updated);
    applyLive(updated);
  };

  if (!settings) {
    return (
      <PanelSection title="TV Focus">
        <PanelSectionRow>Loading…</PanelSectionRow>
      </PanelSection>
    );
  }

  return (
    <PanelSection title="TV Focus">
      <PanelSectionRow>
        <div style={{ fontSize: "0.8em", opacity: 0.8 }}>
          TV: {settings.tv_ip ? `${settings.tv_name || settings.tv_ip}` : "none selected"}
          <br />
          Dock: {docked === undefined ? "?" : docked ? "connected" : "disconnected"}
          <br />
          Showing: {current}
        </div>
      </PanelSectionRow>

      {notice !== "" && (
        <PanelSectionRow>
          <div style={{ fontSize: "0.8em", opacity: 0.9 }}>{notice}</div>
        </PanelSectionRow>
      )}

      <PanelSectionRow>
        <ButtonItem layout="below" disabled={scanning || pairing} onClick={onScan}>
          {scanning ? "Scanning…" : settings.tv_ip ? "Scan for TVs again" : "Scan for TVs"}
        </ButtonItem>
      </PanelSectionRow>

      {found?.map((tv) => (
        <PanelSectionRow key={tv.ip}>
          <ButtonItem
            layout="below"
            disabled={pairing}
            description={`${tv.ip}${tv.mac ? ` · ${tv.mac}` : " · no MAC (wake-on-LAN unavailable)"}`}
            onClick={() => onPick(tv)}
          >
            {tv.ip === settings.tv_ip ? `✓ ${tv.name}` : tv.name}
          </ButtonItem>
        </PanelSectionRow>
      ))}

      {settings.tv_ip !== "" && (
        <PanelSectionRow>
          <ButtonItem
            layout="below"
            disabled={busy}
            onClick={async () => {
              setBusy(true);
              await fireSwitch("manual");
              await refresh();
              setBusy(false);
            }}
          >
            {busy ? "Switching…" : `Switch TV to ${settings.input_id}`}
          </ButtonItem>
        </PanelSectionRow>
      )}

      {inputs.length > 0 && (
        <PanelSectionRow>
          <DropdownItem
            label="Deck's input"
            rgOptions={inputs.map((i) => ({
              data: i.id,
              label: `${i.label}${i.connected ? "" : " (no signal)"}`,
            }))}
            selectedOption={settings.input_id}
            onChange={(o) => patch({ input_id: o.data as string })}
          />
        </PanelSectionRow>
      )}

      <PanelSectionRow>
        <ToggleField
          label="Switch when docked"
          description="Pull the TV to this input when the dock is plugged in"
          checked={settings.auto_on_dock}
          onChange={(v) => patch({ auto_on_dock: v })}
        />
      </PanelSectionRow>

      <PanelSectionRow>
        <ToggleField
          label="Switch on wake"
          description="Pull the TV to this input when the Deck wakes from sleep while docked"
          checked={settings.auto_on_resume}
          onChange={(v) => patch({ auto_on_resume: v })}
        />
      </PanelSectionRow>

      <PanelSectionRow>
        <ToggleField
          label="Rear button shortcut"
          description={`Hold ${chordLabel(settings.chord)} to pull the TV back to this input. The Steam button cannot be used — Steam reserves it.`}
          checked={settings.chord_enabled}
          onChange={(v) => patch({ chord_enabled: v })}
        />
      </PanelSectionRow>

      {settings.chord_enabled && (
        <>
          <PanelSectionRow>
            <DropdownItem
              label="Shortcut buttons"
              rgOptions={CHORD_PRESETS}
              selectedOption={settings.chord}
              onChange={(o) => patch({ chord: o.data as string })}
            />
          </PanelSectionRow>
          <PanelSectionRow>
            <SliderField
              label="Hold time"
              description={`${settings.hold_ms} ms`}
              value={settings.hold_ms}
              min={400}
              max={3000}
              step={100}
              onChange={(v) => patch({ hold_ms: v })}
            />
          </PanelSectionRow>
        </>
      )}

      <PanelSectionRow>
        <ButtonItem layout="below" onClick={refresh}>
          Refresh
        </ButtonItem>
      </PanelSectionRow>
    </PanelSection>
  );
}

export default definePlugin(() => {
  let holdTimer: number | undefined;
  let unregister: (() => void) | undefined;

  // Prime the shared values so the hook behaves correctly before the QAM panel
  // has ever been opened.
  getSettings()
    .then(applyLive)
    .catch((e) => console.warn("[TV Focus] could not prime settings", e));

  // Undocumented internal Steam API. Feature-detect so a Steam update that
  // renames it degrades to the panel button instead of breaking the plugin.
  const held = new Set<number>();

  const input = (window as any).SteamClient?.Input;
  if (input?.RegisterForControllerInputMessages) {
    const reg = input.RegisterForControllerInputMessages(
      (_controllerIndex: number, button: number, bPressed: boolean) => {
        if (!live.chordEnabled || !live.chord.includes(button)) return;

        if (bPressed) held.add(button);
        else held.delete(button);

        const complete = live.chord.length > 0 && live.chord.every((b) => held.has(b));

        if (complete && holdTimer === undefined) {
          // Fire only once the whole chord has been held for the threshold, so a
          // rear grip used as a normal game binding never triggers it.
          holdTimer = window.setTimeout(() => {
            holdTimer = undefined;
            fireSwitch(`held ${live.chord.map((b) => BUTTONS[b] ?? b).join("+")}`);
          }, live.holdMs);
        } else if (!complete && holdTimer !== undefined) {
          clearTimeout(holdTimer);
          holdTimer = undefined;
        }
      },
    );
    unregister = () => {
      try {
        (reg?.unregister ?? reg?.Unregister)?.call(reg);
      } catch (e) {
        console.warn("[TV Focus] failed to unregister input listener", e);
      }
    };
    console.log("[TV Focus] chord hook registered");
  } else {
    console.warn("[TV Focus] SteamClient.Input.RegisterForControllerInputMessages unavailable; chord hook disabled");
  }

  const dockListener = addEventListener<[docked: boolean]>("dock_changed", (isDocked) => {
    console.log("[TV Focus] dock_changed", isDocked);
  });

  return {
    name: "TV Focus",
    titleView: <div className={staticClasses.Title}>TV Focus</div>,
    content: <Content />,
    icon: <FaTv />,
    onDismount() {
      if (holdTimer !== undefined) clearTimeout(holdTimer);
      unregister?.();
      removeEventListener("dock_changed", dockListener);
    },
  };
});
