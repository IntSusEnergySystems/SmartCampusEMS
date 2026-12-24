# A site on one computer (`transport: local`)

For a site without broker, server, MySQL or PHP: one small computer reads the
devices, decides, records and shows. The devices, strategy, overrides, alerts and
`ems-top` are the same as elsewhere; only the place of the data changes.

```yaml
# config/config.yaml
site: <site>
transport: local          # default: mqtt; no `mqtt:` block needed
```

| Process | Command | Reads / writes |
|---|---|---|
| EMS | `python3 -m smartcampus_ems` | the devices; writes both files |
| pages | `python3 -m smartcampus_ems.status_page [--port 8080] [--control]` | the history, read-only; with `--control`, adds orders to the queue |

Both take the site folder from `SMARTCAMPUS_EMS_ROOT`. Neither needs `paho-mqtt`.

## The files

| File | Content |
|---|---|
| `data/history.sqlite` | readings, averages (15 min, 1 h, 1 day), figures per day, last values, alerts, names of the devices and channels, active setpoints |
| `data/control.sqlite` | the command queue `ems_commands`, the versions of the strategy `ems_scripts` |
| `data/web_accounts.json` | the accounts of the pages, if any ("Login") |

Tables and columns have the names of the MySQL schema
([sqlite/](../src/smartcampus_ems/sqlite)); times are UTC. A database made by an
older version gets the new tables and columns at the next start; nothing is
removed. Nothing is ever deleted from the history: one channel read every minute
adds 525 600 rows a year.

- **A channel without a sensor** has a last value (empty), but no rows in the
  history. The first empty value after a real one is recorded: a sensor just lost.
- **Averages** are brought up to date by the EMS at its start and every 15 minutes,
  going back two hours to count late readings. The first time, they are computed for
  the whole history. Same numbers as `server/rollup.py` (tested).

- **Figures per day** (`ems_daily_stats`): for each channel, mean, minimum, maximum and hours covered;
  for a power (W, kW), also the energy in each direction, in kWh. A day is a day of the computer's
  time zone. It is computed once, two hours after midnight; the first time, for the whole history.
  A reading counts until the next one; after a hole of more than 5 minutes, for one minute. The energy
  comes from the powers read each minute: an indication, not a meter. No cost: the campus
  statistics of a battery use price formulas that are in the pages of its site.

## Commands

A row added to `ems_commands` (`site`, `device`, `command`, `params` in JSON,
optionally `execute_at` in UTC) is taken within a second; the EMS writes `done` or
`failed` and the reason. A command more than 10 minutes overdue is refused, as on the
server: an EMS that was stopped must not act on old orders. The commands are those of
[ems_control.md](ems_control.md); for a relay of a LOGO!, for example:

They come from the control page, or by hand:

```sql
INSERT INTO ems_commands (site, device, command, params)
VALUES ('<site>', '<device>', 'on', '{"control": "q2"}');
```

## The status page

Read-only: last values, active alerts, curves from 6 hours to a year. It listens on
127.0.0.1 only and reading needs no login; open it through SSH:

```bash
ssh -L 8080:127.0.0.1:8080 <user>@<computer>
```

« Jours », next to it, draws the figures per day over a week to a year, with a table.
A channel without a single day of one hour of readings (an input without a probe) is only named.

## The control page

« Commande », next to the status page, only when the server is started with `--control`.
It offers the controls that have a `control:` block in the device registry, with the bounds
written there ([ems_control.md](ems_control.md), "Other kinds of controls"). For a relay of a LOGO!:

```yaml
    options:
      outputs: [2]          # the EMS may drive Q2; without this, no order can reach it
    control:
      items:
        - { id: q2, kind: switch, label: Circulateur, measure: { channel: q2 } }
```

- An order holds until further notice or for a time, now or from an hour within 7 days.
  « Rendre la main » lifts it: the EMS, or the program of the device, decides again.
  « Arrêt » is an order like another: it holds the relay open.
- On a battery, a negative power discharges and 0 gives the control back (unless
  `zero: hold`), as on the campus pages. When the measured channel counts the other way,
  `measure: { scale: -1 }` puts both in the same direction.
- Under automatic control, the page takes no manual order: switch the control to manual first.
- The page checks each order and adds it to the queue; the EMS checks it again, applies it
  and writes the answer, which the page shows. The page process never talks to a device.
- **Who can give an order**: without any account, whoever can open a connection to 127.0.0.1 on
  that computer. Orders sent from another web site open in the same browser are refused.
  With an account, or from outside: only a person who is logged in (below).

## Login

Reading never needs one. Orders do as soon as an account exists, on the computer itself too.

```bash
python3 -m smartcampus_ems.status_page --add-account <name>      # asks for the password; again to change it
python3 -m smartcampus_ems.status_page --remove-account <name>
```

Run it as the user of the page service, with its `SMARTCAMPUS_EMS_ROOT`: the accounts are in
`data/web_accounts.json`, readable by that user only, as scrypt hashes. A change works at once, and
ends the sessions of that account. A session lasts 30 days, or until the page service restarts.
After 5 wrong passwords in a row each new attempt has to wait, up to 5 minutes; attempts from
outside never make the person on the computer wait.

**From outside**, the pages stay on 127.0.0.1 behind a proxy that does HTTPS, on the same computer or at
the other end of an SSH tunnel. Name the address it answers to, else its visitors can only read:

```yaml
web: { names: [energy.example.org] }
```

The proxy must keep the name used by the visitor (Apache: `ProxyPreserveHost On`) and let `POST`
through; without the first, every order is refused. From such a name, an order always needs a login.

## The strategy page

« Stratégie », only with `--control` and `strategy: { enabled: true }`: the script `step(ems)`
([ems_strategy.md](ems_strategy.md)) in a text field, the names of the controls and channels to
insert, its state and its journal.

- **Always behind a login**, on the computer itself too: a script is code that this computer runs.
  Without an account, nobody can read or change it from the page.
- The page queues the new text; the EMS compiles it, and keeps the old one if it is wrong, with the line
  and column of the mistake.
- Each text sent is a version, with a note. Open one and save it to put it back in service. A script changed
  on the computer itself is kept as a version too, before it is replaced. If it changed while
  the page was open, the page asks to read it again first.
- A new site starts from `config/strategy.<site>.sample.py`, if there is one.

## Pages of the site

What describes one site belongs in that site's repository. Its own pages go in a `pages/`
folder next to `config/`; `deploy/assemble.sh` copies it. List them in `config.yaml`:

```yaml
pages:
  - { file: rooms.html, title: Pièces }      # served at /rooms, with a link on every page
  - { folder: docs, title: Documentation }   # served at /docs/, opens its index.html
```

The menu follows this list, after « État » and « Jours » (« Commande », « Stratégie »): a new section is one more line.

**A folder** is served as it is on disk, for technical notes, photos or manuals: HTML, CSS, images,
PDF, sub-folders. No hidden file, no list of its content, nothing outside it. Its pages keep their
own style and menu; give them a link to `/` to come back. The site's `deploy` puts it in `pages/`.

**A page** is one complete HTML file, in small letters, digits, `-` or `_`. It can use what the
other pages use:

| | |
|---|---|
| `/page.css` | colours (light and dark), tables, buttons, cards |
| `/page.js` | `get(url)`, `post(url, body)`, `heading(state, '/rooms')`, `el`, `svg`, `fmt`, `ago`, `stamp` |
| `/api/state`, `/api/series` | last values, alerts, thermostats; curves |
| `/api/control`, `/api/order`, `/api/cancel` | only with `--control` |

## Example

[tests/fixtures/sites/local](../tests/fixtures/sites/local) is a complete site with two
Siemens LOGO! bases; [tests/test_local_site.py](../tests/test_local_site.py) runs it on
a fake LOGO! (`tests/fake_logo.py`). The options of the LOGO! are at the top of
[drivers/logo_s7.py](../src/smartcampus_ems/drivers/logo_s7.py).
