# When the EMS stops: guard relay and watchdog

A relay keeps its last state when the EMS stops. Before the EMS drives anything that matters
without it (a heat pump, heating valves), two things must exist. Both are off by default.

| If | then |
|---|---|
| the EMS is stuck | systemd restarts it (watchdog) |
| the EMS, its computer or the network is down | the guard relay falls, and what it feeds goes back to a safe state (heartbeat) |

## Heartbeat

One free output of the device, in its options:

```yaml
    options:
      outputs: [1, 2]
      heartbeat: 7          # not one of `outputs`: no order can reach it
```

- The EMS **toggles** it every 60 s, on its own clock: « Mode rapide » and a strategy that changes
  the cadence have no effect on it.
- It beats only while full cycles succeed. A cycle that ends in an error stops it.
- It starts once the relays of `outputs` are at rest, after a start.
- When the device does not answer, it tries again every 10 s, raises an alert, and `ems-top` shows
  « battement ✗ ».
- Several devices can each have their own.

**The guard relay** must fall when the output stops *changing*, at 1 as at 0, for about 3 minutes
(three beats). A simple off-delay timer is not enough: it would stay on if the output
stuck at 1. Use a relay retriggered by both edges, and wire through its contact whatever must
fall with the EMS. Test it by stopping the service, and by cutting the network.

## Watchdog

In the systemd unit of the EMS:

```ini
[Service]
Restart=always
RestartSec=10
WatchdogSec=90
```

The main loop tells systemd that it turns, also while it waits between two cycles. After 90 s
without news, systemd kills and restarts it. Choose a time:

- longer than the longest cycle: all the devices silent, plus the strategy's `timeout_s`;
- short enough for the heartbeat to come back before the guard relay falls: 60 s (last beat before)
  + `WatchdogSec` + `RestartSec` + the first cycle, under 3 minutes.

For a computer that freezes altogether, the watchdog of the machine itself, if it has one:
`RuntimeWatchdogSec=30` in `/etc/systemd/system.conf`.

Code: `src/smartcampus_ems/heartbeat.py`. Tests: `tests/test_heartbeat.py`.
