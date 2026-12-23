# Phoenix Contact EEM-MA371 — Modbus / REST access

Guide for reading the site energy meter over Modbus TCP (and REST) from the lab Raspberry Pi (`<PI_B49>`), for B49 (domestic lab) and B52 (university site).

**Device family:** Phoenix Contact **EMpro** — model **EEM-MA371** (Rogowski current inputs, Modbus/TCP, display). Order no. **2908307**.

**Last tested:** 2026-06-22 from `<PI_B49>` (`10.0.0.155`) via `ssh <PI_B49>` — meter at B49 home LAN `10.0.0.11`.

Official user manual (PDF, repo): [EEM_5.pdf](https://smartcampus.fsa.uliege.be/technical/compteur_EEM-MA371/EEM_5.pdf) (Phoenix Contact EMpro DIN rail documentation).

---

## Sites

| Site | Role | Network access from Pi | IP (known) |
|------|------|------------------------|------------|
| **B49** | Grid / site metering (domestic lab) | Direct on `10.0.0.0/24` | **`10.0.0.11`** |
| **B52** | TGBT / TDx metering (university) | Behind EWON (`193.190.125.62` per `EMS/README.md`) — not on home LAN | *(configure on site LAN)* |

Both buildings use the **same meter model** (EEM-MA371). Register map and protocols are identical; only IP routing differs.

---

## Connection (Modbus TCP)

| Parameter | Value |
|-----------|-------|
| Protocol | Modbus TCP |
| Port | **502** (fixed, not configurable) |
| Unit ID | **1** works; Phoenix recommends **255** on TCP — the EMpro **ignores** unit ID on Modbus/TCP (device is addressed by IP) |
| Function codes | **3** (read holding registers) |
| Parallel connections | Max **4** Modbus/TCP clients |

Web UI: **HTTP port 80** (`EMpro Webserver`). Integrated register table export is available in the web interface (Communication → register table).

REST API (read-only, JSON): **`http://<ip>/api/v1/`** — simpler than Modbus for ad-hoc reads.

No `pymodbus` on the Pi; raw sockets are sufficient.

---

## Data format

### Register addressing

Phoenix uses **hexadecimal table numbers as decimal Modbus addresses**:

| Table (hex) | Decimal address | Content |
|-------------|-----------------|---------|
| `0x0000` | 0 | Device identification (ASCII) |
| `0x0100` | 256 | Firmware / version strings |
| `0x8000` | 32768 | **Instantaneous measurements** (Fl32) |
| `0x8100` | 33024 | **Energy totals** (Fl32, Wh / varh) |
| `0x8200` | 33280 | Tariff meter values (Fl32) |

> **Important:** The older PC Worx library tables **`0x1000`** / **`0x1100`** (EEM_5 function blocks) return Modbus exception **2** (illegal address) on firmware **1.6.0** tested here. Use **`0x8000`** / **`0x8100`** instead.

### Fl32 (IEEE-754 single)

- **2 holding registers** per value.
- **Low 16-bit word first**, high word second (opposite of SMA native encoding).

```python
def f32_lo_hi(lo_reg, hi_reg):
    return struct.unpack(">f", struct.pack(">HH", hi_reg, lo_reg))[0]
```

Positive active power **P** = consumption (import); **negative P** = delivery (export) to the grid.

---

## Register map — essentials

### Instantaneous values — table `0x8000` (verified 2026-06-22)

Each row: **register address (hex)** = offset from `0x8000` in **16-bit words** (2 words per float).

| Quantity | Reg (hex) | REST id | Unit |
|----------|-----------|---------|------|
| Line voltage U12 | `0x8000` | `u12` | V |
| Line voltage U23 | `0x8002` | `u23` | V |
| Line voltage U31 | `0x8004` | `u31` | V |
| Phase voltage U1 | `0x8006` | `u1` | V |
| Phase voltage U2 | `0x8008` | `u2` | V |
| Phase voltage U3 | `0x800A` | `u3` | V |
| Frequency | `0x800C` | `f` | Hz |
| Current I1 | `0x800E` | `i1` | A |
| Current I2 | `0x8010` | `i2` | A |
| Current I3 | `0x8012` | `i3` | A |
| Current In | `0x8014` | `in` | A |
| Total active power | `0x8016` | `p` | W |

Further fields in the same table (reactive power per phase, apparent power, power factor, etc.) follow the Phoenix `EEM_UDT_8000` layout documented in the [EEM_5 PC Worx library](https://smartcampus.fsa.uliege.be/technical/compteur_EEM-MA371/EEM_5.pdf) from offset `0x8018`.

### Energy totals — table `0x8100`

| Quantity | Reg (hex) | REST meter id | Unit |
|----------|-----------|---------------|------|
| Total active energy demand (import) | `0x8100` | `ea-pos-total` | Wh |
| Total reactive energy demand | `0x8102` | `er-pos-total` | varh |
| Total apparent energy | `0x8104` | `es-total` | VAh |
| Total active energy delivery (export) | `0x8106` | `ea-neg-total` | Wh |
| Total reactive energy delivery | `0x8108` | `er-neg-total` | varh |

---

## Commands

### REST — one-shot status (simplest)

```bash
ssh <PI_B49> 'curl -s http://10.0.0.11/api/v1/measurements | python3 -m json.tool | head -60'
ssh <PI_B49> 'curl -s http://10.0.0.11/api/v1/meters | python3 -m json.tool | head -40'
ssh <PI_B49> 'curl -s http://10.0.0.11/api/v1/information | python3 -m json.tool'
```

### Modbus — one-shot status (Python)

```bash
ssh <PI_B49> 'python3 <<'"'"'EOF'"'"'
import socket, struct
IP = "10.0.0.11"
UID = 1

def read(addr, count):
    pdu = struct.pack(">BBHH", UID, 3, addr, count)
    s = socket.create_connection((IP, 502), 5)
    s.sendall(struct.pack(">HHH", 1, 0, len(pdu)) + pdu)
    r = s.recv(4096); s.close()
    if r[7] & 0x80: raise RuntimeError(f"Modbus exception {r[8]} @ {addr}")
    d = r[9:9+r[8]]
    return struct.unpack(">" + "H"*(len(d)//2), d)

def f32(regs, off):
    lo, hi = regs[off], regs[off+1]
    return struct.unpack(">f", struct.pack(">HH", hi, lo))[0]

r = read(0x8000, 24)
print(f"U1/U2/U3: {f32(r,6):.1f} / {f32(r,8):.1f} / {f32(r,10):.1f} V")
print(f"I1/I2/I3: {f32(r,14):.2f} / {f32(r,16):.2f} / {f32(r,18):.2f} A")
print(f"P:        {f32(r,22):.1f} W")
print(f"f:        {f32(r,12):.2f} Hz")
e = read(0x8100, 10)
print(f"Import:   {f32(e,0):.1f} Wh")
print(f"Export:   {f32(e,6):.1f} Wh")
EOF'
```

### Device identification (Modbus `0x0000`)

```bash
ssh <PI_B49> 'python3 -c "
import socket,struct
ip=\"10.0.0.11\"
pdu=struct.pack(\">BBHH\",1,3,0,20)
s=socket.create_connection((ip,502),5)
s.sendall(struct.pack(\">HHH\",1,0,len(pdu))+pdu)
r=s.recv(256);s.close()
regs=struct.unpack(\">\"+\"H\"*(r[8]//2),r[9:9+r[8]])
print(\"\".join(chr((x>>8)&0xFF)+chr(x&0xFF) for x in regs).split(chr(0))[0])
"'
```

Expected substring: **`EEM-MA371`**.

---

## Field test — B49 — 2026-06-22

### Device (REST `/api/v1/information`)

| Field | Value |
|-------|-------|
| Model | **EEM-MA371** |
| Article no. | 2908307 |
| Serial | 1377777474 |
| Firmware | 1.6.0 |
| Hardware | 4.0 |
| MAC | CC:CC:EA:93:69:E0 |

Modbus ASCII at `0x0000` also reports **`EE-MAM371`** and firmware string **`6.1.6`** at `0x0100` (display vs. communication version).

### Live readings (Modbus `0x8000` vs REST)

| Quantity | Modbus | REST | Match |
|----------|--------|------|-------|
| U1 | 232.7 V | 232.7 V | ✓ |
| P | −4680 W | −4680 W | ✓ (export) |
| f | 50.02 Hz | 50.02 Hz | ✓ |
| I1 | 6.83 A | 6.83 A | ✓ |
| Import energy | 78354 Wh | 78354 Wh | ✓ (`0x8100`) |
| Export energy | 102856 Wh | 102856 Wh | ✓ (`0x8106`) |

Grid voltages are balanced (~233 V per phase), consistent with the recovered SMA inverter state documented in `docs/B49_local_network.md`.

### Notes

- **Rogowski inputs:** MA371 expects Rogowski coil interfaces; readings above confirm the measurement chain is active.
- **Eniris EMS** also reads this meter; avoid concurrent Modbus writes (registers are mostly read-only for process data).
- For the **full** register map (harmonics, tariffs, statistics), use the meter web UI register table or the Phoenix EMpro online help.

---

## Related files

| File | Purpose |
|------|---------|
| [EEM-MA371 user manual (PDF)](https://smartcampus.fsa.uliege.be/technical/compteur_EEM-MA371/EEM_5.pdf) | Phoenix Contact EMpro documentation |
| [Compteur EEM-MA371 — page technique](https://smartcampus.fsa.uliege.be/technical/compteur_EEM-MA371/) | Site integration summary |
| `docs/B49_local_network.md` | B49 LAN inventory; SMA inverter |
| `docs/EEM_MA371_modbus.md` | This meter — Modbus / REST |
| `EMS/README.md` | EWON / Eniris network (B52 / B49 university path) |
