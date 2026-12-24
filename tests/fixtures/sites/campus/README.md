# Two real installations, for the tests and as examples

B49 is a domestic lab (PV, home battery, bidirectional car charger), B52 a university building
(PV, 193 kWh battery, 5 DC and 10 AC chargers). `config/` holds a copy of their files, taken from
the private repository of the campus:

- `devices.<site>.yaml`: the devices, their controls, the calculated totals;
- `web.<site>.yaml`: what the web pages show ([docs/web_config.md](../../../../docs/web_config.md));
- `override.sample.<site>.yaml`, `strategy.<site>.sample.py`: first manual-setpoint file and first script.

Many tests load them, so that a change of the core is checked against two real sites. They are
**not** what runs there, and nothing outside `tests/` reads them. To follow a change on the campus,
copy the file again, replace SSH aliases by placeholders and run `python3 tools/check_public.py --strict`.

Smaller examples: [demo](../demo/) (a site with a web server) and [local](../local/) (one computer).
