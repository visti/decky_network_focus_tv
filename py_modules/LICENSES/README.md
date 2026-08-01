# Third-party licenses

`py_modules/` contains vendored copies of the following projects. Their license
texts are reproduced in this directory as required by each license's attribution
clause. None of them are modified, except that the optional
`websockets/speedups` C extension is omitted so the bundle stays pure Python;
`websockets` falls back to its own Python implementation automatically.

| Package | Version | License | Upstream |
|---|---|---|---|
| bscpylgtv | 0.5.2 | MIT | https://github.com/chros73/bscpylgtv |
| websockets | 17.0.1 | BSD-3-Clause | https://github.com/python-websockets/websockets |
| sqlitedict | 2.1.0 | Apache-2.0 | https://github.com/piskvorky/sqlitedict |

The plugin itself is BSD-3-Clause; see the LICENSE file in the repository root.
