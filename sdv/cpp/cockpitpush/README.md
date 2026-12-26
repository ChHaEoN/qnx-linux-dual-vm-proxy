# cockpitpush: keeps the cockpit app's view of the Orin current

`sdv-cockpit-push` is one host process on the Orin, beside the AAOS bridge. It feeds the cockpit app's speed warning and
its links and updates page.

- **The status.** When the OTA status file, the cockpit agent's report or its last refused wish (`refused.json` beside the
  report) changes, or the last one goes old, it runs `sdv-app-status`, which reads them by its own rules and sends them. It ends its own adb call before this program ends it (`STATUS_TIMEOUT_NS`). A refused file is not tried again until it changes.
- **The live record.** The speed warning and the limit, from `overspeed-warning`'s two values in the databroker (no
  data unless the app says `running`: a degraded one has no speed to judge), and
  the connector's own word on its link to the cloud, from the file after `--cloud` (`cloud-link.json` in the connector's
  spool directory). They go to
  the app's `LiveReceiver` as one explicit broadcast of closed words: at each change, and again before the app takes the
  last one as too old (`LiveModel.kt`). A call that hangs is ended after `LIVE_TIMEOUT_NS` and the record sent again in
  the next pass, so one hung adb call does not take the warning off the screen; after two failures in a row it waits
  `RETRY_NS`. While the app warns, the status goes only right after a live record that was taken.

- **The update**, with `--update` and `--answer`. ota-lite's `update.json` ([sdv/ota](../../ota/README.md)) goes to the app's
  `UpdateReceiver` when it changes, its texts as base64url, so no word of a statement reaches a shell. While an offer has
  no answer the app is asked every `UPDATE_POLL_NS`. The app answers in the broadcast's result: the offer's `ask` and
  statement digest, the call's nonce, then `shown`, `yes` or `no`. The program writes that to the answer file, through a rename, and only
  when all three are this call's and the offer is still the one in `update.json`. The call that puts a question brings no answer
  yet, and after a `yes` or a `no` no other answer to it is taken. An app from before the nonce gets no answer through
  (`answer-refused` in the log, again every 10 minutes while the question is open, and `vehicle.py status` says it), so the app
  goes first. The nonce stops a reply recorded earlier or made without the call. It
  does not stop who reads the call: root on the Pi 5, or a host between the two boards, since adb is not encrypted. Without the two arguments no update is read or sent.

```
sdv-cockpit-push run --serial-file F --adb /path/to/orin-adb --app-status /path/to/sdv-app-status
                     [--status F] [--report F] [--databroker 127.0.0.1:55555]
                     [--cloud /run/sdv-local/spool/v1/cloud-link.json]
                     [--update /run/sdv-local/status/v1/update.json --answer /run/sdv-local/spool/v1/update-answer.json]
```

F after `--serial-file` holds the Pi 5's adb serial on one line, in a file of mode 0600 of the user's own; no output
names it. Every path is absolute. SIGTERM stops it. Stdout holds one JSON line per event.

The receivers of the app are not exported, so the sender must be root on the Pi 5. The bridge's sink makes it so; this
program runs neither `adb connect` nor `adb root`. Start it after the sink.

Where no connector is started the cockpit reads NO DATA for the cloud, not "Not connected": nobody there knows it.
The cloud word is the connector's: a connection to the twin is in use, or none is. It is not known without `--cloud`, and when
the file is missing, of another form or over 30 s old, as after the connector was killed or while it hangs. It does not say that a
message arrived, and a link that broke without a word counts until the keep-alive finds it. No other program's connection counts
for it, but any program that can write the spool directory can write the file.

Test: `tests/test_sdv_cockpitpush.py`. What it does not show: the Orin, its adb server, the Pi 5 or any timing.
