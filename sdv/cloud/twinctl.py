#!/usr/bin/env python3
"""twinctl.py -- the twin's create and teardown driver, with a dry run (the minimal cloud twin).

WHAT IT IS
  Standard-library Python over the AWS CLI. Every call is an argv list handed to subprocess with no shell: Git
  Bash rewrites an argument such as a log group's name into a Windows path, and the service's topic names are full
  of `$`. Every JSON document a call needs is a file of templates/ with @@NAME@@ placeholders: rendered, parsed
  back, checked, written to the render directory and passed as file://<path> in the form the platform opens.

  ONE STEP TABLE (table()) drives every command. Per step: its id and row number, the create calls,
  the reads that prove it, the delete calls, what it depends on, its listing call, and whether the owner makes it
  by hand. `plan`, `apply`, `status`, `teardown` and `verify-gone` are walks of that one table. One step can be
  ADOPTED instead of made: IoT's own log group, which the service makes itself once logging was ever on in the
  region. If it is there before the twin, `apply` refuses it as not ours and names the owner's choice: delete it
  by hand, or keep it and set TWIN_IOT_LOG_GROUP_ADOPT=1. Adopted, it is a step of the owner's kind: read and held
  to the render, never created and never deleted here.

THE COMMANDS
  literals            write <state>/literals.json from the names file and the state, for the redactor and the
                      scanner. Prints nothing. Refuses a value under 8 characters and one a search of this work
                      tree already finds, by its position, never by the value.
  build-breaker       build the breaker function's zip from sdv/cloud/breaker/breaker.py into the file
                      TWIN_BREAKER_ZIP names, outside every work tree: one entry under the name the handler asks
                      for, stored, with a fixed time and mode, so two builds give the same bytes under any Python.
                      Prints its sha256, in hex and in the form the service reports a function's code in. Refuses
                      a source with a carriage return, one with no handler, and one that holds a literal of the
                      state. Sends no call. THE ZIP IS HELD TO THE SOURCE: `apply function` (and `plan`) refuses a zip
                      that is not the build of the breaker's source as it stands, with its render printed and saying
                      so; `status` says beside the function's line when the source has changed since the build the
                      function was made from, and does not fail on it (the account runs what was approved).
  baseline            store what every listing returns, before the first create.
  plan [--no-cli]     render every call of every step, and every call a command sends that is no step's own (OTHER),
                      check every document, and give each call to the CLI itself to read offline
                      (--generate-cli-skeleton output, no AWS_ variable of the caller, two empty credential files, a
                      closed local endpoint and proxy, after a control call under the same settings failed).
                      Executes nothing. It also holds the operator role's rendered policy to every call it lists
                      (operator_gaps()): each needs an action the policy allows and no Deny statement names. With
                      --rehearsal, whose table holds no role, the twin's policy is rendered from the same names, written
                      nowhere, and held to the rehearsal's calls: they are sent under that role too. Two
                      limits of the CLI, seen on 2.35.1: the calls that take an output file know no skeleton and
                      are read by nothing (SKELETON_UNSUPPORTED), and a sample reply that fails the CLI's own
                      validation is told from a refused argument line by line (sample_only()). For such a call
                      only the options' names, the required options and each value's form were read: the service
                      model's validation of the call's own arguments never ran. plan names these calls by service
                      and operation (no value) on a line and in plan.json (read_names_and_forms_only).
  apply STEP          print the step's calls and documents, redacted, and the render's sha256; refuse unless the
                      same step and hash come back as --approve STEP:HASH. Then: the caller must be an assumed
                      session of the operator role; read (refuse what exists and is not ours); create; read back
                      and compare with the intent; record. One printing lets ONE run of the calls through. A step
                      recorded as being deleted is not made again before `verify-gone STEP`, or its teardown run
                      again, recorded it as deleted. The certificate, which is read by an id only a reply gives
                      and so by no name before its create, is held to its listing instead: with a name there
                      that neither the baseline nor a state knows, nothing is created (listed-not-ours).
  update-code function
                      replace the breaker function's code in place with the zip at TWIN_BREAKER_ZIP, for a source change
                      of breaker.py alone: printed, and run by its own approval, as `apply` prints and runs a render
                      (--approve function-code:HASH). Its calls: `lambda update-function-code` with that zip, the CLI's
                      wait until the update is complete, and the read-back. It refuses, each by its name and before any
                      write: the function's step not recorded as made, or the function not found; a zip that is not the
                      source's build (zip-not-the-source, as `apply function`); the zip the function was made from
                      (nothing-to-update); any difference of the function from its render but its code (printed); a
                      caller that is not the operator role. Read back with the new zip's CodeSha256, the state records
                      that zip as the function's input, and function-status and the dry trip as needing to run again
                      (`stale`, which `status` says); what stood on the code that was there is taken back with them, as
                      when the function is made anew: the alarm tests and reattach-policy are `stale` too, and a step
                      that needs one waits until it ran again (go-live among them); on a twin that is live the dry trip
                      and each alarm test cut as a trip does when they run again, and `restore` gives the calls that
                      make it live again. A call that fails or whose reply is lost leaves the function `updating` with
                      the call on record, and nothing is retried: `status` and a new update-code read the function's
                      code and settle the record to the zip it is, after its LastUpdateStatus (InProgress: refused,
                      `update-in-progress`, the record stays `updating`; Failed: the zip it was made from, the previous
                      code running; the three values and their meaning from the documentation as remembered, not read
                      from a live account), or, when it is neither, `update-code` refuses (`update-unsettled`) and
                      `status` says so.
                      THE OPERATOR ROLE'S POLICY holds lambda:UpdateFunctionCode on the function while a code update is
                      due (the function stands on another build than the source's) or on record, and only then, so that
                      no other render moves; `plan` then covers the update's calls. Changing the role in the account is
                      the owner's, by hand (IAM).
  update-alarms [STEP]
                      THE THRESHOLDS IN PLACE: the alarms of a step take their render's numbers, printed and run
                      by one approval (--approve STEP:HASH). STEP is `alarms` (the default: the five breaker alarms,
                      and row 19's while its step stands, from the thresholds file), `cost-alarms` or `pull-alarm`
                      (this file's). Only an alarm whose threshold differs is sent. Refused, each by its name and
                      before any write: a step not recorded as made (alarms-not-made), an alarm that is missing
                      (alarms-not-found), one that differs in anything else (alarm-differs), one that is in ALARM
                      (breaker-not-armed). Nothing that stands on the alarms is taken back: what they act on does
                      not change.
  update-policy STEP [--back|--done]
                      A DEVICE POLICY'S NEW TEXT IN PLACE, for `policy`, `fleet-policy-k` and `wish-policy[-k]`: a
                      new version, made the default; no certificate, attachment or connection is touched, so the
                      twin stays up. Printed, and run by its own approval (--approve STEP:HASH). The version before
                      is kept: --back makes it the default again and deletes the new one, --done deletes it. Refused
                      by name: the step not made (policy-not-made), the document already the render
                      (nothing-to-update), a version still kept (policy-version-standing), none kept
                      (no-policy-version), a default that is not the new one (policy-differs). A lost reply is
                      settled by the next run's read. The operator policy holds the three version calls, never on
                      IAM. Does not demonstrate: when the service takes the new version up.
  update-rule [--back]
                      THE STORAGE RULE'S NEW SQL IN PLACE, INSIDE A PLANNED CUT: `iot replace-topic-rule` with the
                      render's payload, which holds the rule disabled. It prints the SQL as read and the SQL to come,
                      at any time; the run (--approve rule:HASH) is refused outside the cut (not-in-a-planned-cut):
                      no dry trip on record, a twin not read as cut, a breaker alarm in ALARM. The former SQL is kept
                      in the state, and --back puts it back, inside a cut too. Refused by name as well: the rule not
                      made (rule-not-made) or not found, a difference in more than the SQL (rule-differs), the SQL
                      already there (nothing-to-update), none kept (no-rule-before). A lost reply is settled by the
                      next run's read. Does not demonstrate: that a stored object holds the columns.
  update-config function
                      THE FLEET: replace the function's time-out and environment in place with its
                      render for the breaker's set, the sibling of update-code: printed, and run by its own approval
                      (--approve function-config:HASH). Its calls: `lambda update-function-configuration` with the set's
                      time-out and environment, the CLI's wait, the read-back. It refuses, each by its name and before
                      any write: the function's step not recorded as made, or the function not found; a code update due
                      (code-first); a car of the set whose attachments are not made and proven (step-needs); any
                      difference of the function from its render but its time-out and environment (function-differs,
                      printed); the two already the render's (nothing-to-update); a fleet certificate that reads ACTIVE
                      (fleet-active-standing); a breaker role that, AS READ, does not allow every certificate, client
                      and policy of the set (breaker-role-short); a caller that is not the operator role. The update is
                      on record before it is sent (`updating`, update.kind "config") and never retried; the record holds
                      the sha256 of the time-out and the variables as read and as rendered, never the values. Every
                      settler (`status`, update-code, update-config) settles the function's record by its kind: a code
                      record as above, a configuration record by the two fields as read against the RECORDED hashes
                      (InProgress refused; `to`, updated, and function-status and the dry trip run again with what stood
                      on the function; `from`, not updated; neither, update-unsettled; Failed adds a word and overrides
                      nothing). The operator policy holds lambda:UpdateFunctionConfiguration while a fleet car's
                      steps, the pull steps or the orders' shadow's are in the table, or such an update is on record.
  status              the proving reads of every step as states, never values; each alarm's state, whether its
                      actions are enabled and what they target; the function's reserved concurrency. Fails when
                      the function's certificates are not exactly the twin's, or when an ACTIVE certificate of the
                      account is outside the twin's set. A read that is denied is said in its place and stops
                      neither assertion; a read an assertion stands on, denied, fails that assertion. A step that
                      has no read at all (no id in the state) is said so, never "not found". A go-live step whose rule
                      or certificate is read and is not live says `not live (tripped, or not made live)`: what a trip
                      leaves is there, and is not "not found". The function's code is
                      held to the sha256 the state recorded when it was made, and a zip at the path that is no
                      longer that one is said beside it. It fails when the twin was made live and cost-alarms do not
                      stand, when a device policy is not its render (update-policy), and when the pull certificate is
                      ACTIVE without its own cut (pull_block). After the alarms' lines it prints the sha256 of the
                      thresholds file the alarms are rendered from (TWIN_THRESHOLDS, as it stands and as derive.py's
                      check and the owner's design take it): the burst tool is given that hash and refuses any
                      other file (sdv/cloud/burst). A hash of the file's bytes, never a count of it.
  trip                invoke the function with {"manual": "trip"}, then `status`. The owner's one-command stop: it
                      asks for no approval, because stopping is the safe direction and is reversible. ITS FIRST ACT
                      is the file of the manual stop's four calls by hand, <state>/trip-by-hand.txt, written before
                      anything of the trip can be refused: for this twin, as far as the names file and the state
                      give them. With a fleet car's certificate on record, the file also holds three
                      calls for each fleet car, after the four: its certificate INACTIVE, its connection deleted,
                      its own policy detached. A call whose every value is there is a line to run; a call that lacks one is a
                      comment with its slot left in, and each open slot is said by the key its value comes from.
                      The certificate's id is taken from the state only when the state was made under the account,
                      region, prefix and thing the names file gives now; a state that records no names yet (one made
                      before its first write, or one whose entry `names` was taken out on the salt-missing advice)
                      gives its certificate with no comparison. Otherwise another twin's id is not put beside this
                      twin's names. The file's place is printed; its content, which is unredacted, never is.
                      A literals file that is missing or behind does not stop a trip (the names file's and the
                      state's own values are taken), nor does a state that cannot be read (the invoke goes by the
                      names file, and the state is not written), nor an identity that cannot be read, nor another
                      operator role or profile than the state was made under: THE STOP IS HELD TO THE ACCOUNT ONLY.
                      Nor another bucket suffix or notice's switch: no call
                      of a stop is made of either.
                      A caller of ANOTHER account is refused: its function is not this twin's. NO ENDING OF A TRIP
                      IS ONLY A REFUSAL: one that ends before its invoke holds the file already, and after the
                      refusal the four calls are named once more, with the file's place; where no file could be
                      written they are printed with their slots and the keys the slots are made of.
                      THE STOP NEEDS NO OPERATOR ROLE: a names file that lost TWIN_OPERATOR_ROLE, or gives it in a form
                      the driver does not take, is said by the key and the trip goes on (every other command is
                      refused). A reply to the read of the caller that names no account is an identity that could
                      not be read, not another account. IN THE FILE a call is written without --profile where the
                      names file gives none in its form (the manual stop's calls have none: the profile is the shell's),
                      so a profile alone costs no call; where the certificate's id is open, a comment gives the read
                      that finds it in the account; a rehearsal's trip says in the file's head and on the terminal
                      that the file is the rehearsal's set's; and when the write could not take the file's place,
                      the file it got as far as (trip-by-hand.txt.tmp) is named if it holds this run's calls whole.
                      A command line that names `trip` and cannot be read gets the file too, in the state directory
                      it names by --state or by TWIN_STATE; of the words it could not read only the options' names
                      are printed, each as typed up to its `=`. With no CLI that runs, the manual stop's console way is
                      named after the calls.
                      A trip that ran, like the dry trip (`apply dry-trip`), prints what the function's own record
                      says each write was answered, in the form a write word has and in no other: a write the
                      service answered with an error passes when its read-back shows the cut, and is said.
                      `status` follows also when the invoke failed or ended in a function error: it is the manual stop's
                      proof for the calls by hand. AN INVOKE THAT WAS SENT AND WHOSE ANSWER IS NOT KNOWN (a reply that
                      is no JSON, a CLI cut off, a reply that could not be written) is said so: the function may have
                      run, `status` follows, and the trip is not called refused before its invoke. THE CALLER IS READ
                      ONCE MORE BEFORE A TRIP'S STATUS: when the profile now answers for another account, no status
                      is printed (it would be that account's all-clear) and the trip ends as a refusal.
                      An invoke that was throttled is said to have met a run of the
                      function (it runs one invoke at a time), and `status` is read before anything is done by
                      hand. A function error is said by its kind and by the file its message is read in; the
                      function's own failure message is printed only when the error's type is the breaker's own
                      and every clause of the message is one of the function's own sentence forms (OWN_CLAUSES).
  restore             render the reverse calls and their proofs for the owner to run. Refuses while a
                      breaker alarm is missing, has its actions disabled, or is in ALARM. An alarm over an hour or a
                      day stays in ALARM until its window has passed: it alone is judged by its own metrics, read
                      from two minutes after its change (what came before is what the cut answered), over ten
                      minutes at least and with a complete reply. It is let pass when what was counted since is under
                      the share of its threshold that this time is of its period, and only while the twin reads as
                      cut; the reason is printed and kept in the state. No alarm's state is ever set by hand. Until
                      that alarm reads OK again it cannot fire: the others stand for it.
  teardown [STEP]     the table in reverse. Without STEP: the order. With it: that step's delete calls and their
                      hash, refused without --approve STEP:HASH, refused while a later step still stands, and
                      refused on its own precondition (a certificate INACTIVE and detached, a thing with no named
                      shadow listed, a bucket empty). Emptying a bucket is the step `bucket-objects`, with an
                      approval of its own that names what is listed at that moment. No file a create took its
                      content from (the signing request, the zip) has to be there still. A render that stands on a
                      value the state has lost (the certificate's id) is refused whatever it holds: no delete call
                      is printed or sent on a placeholder. A step with nothing to read is never "read back, not
                      found". Every create call is on record before it is sent, and stays there however it ended:
                      a call whose reply was lost (a reply that is no JSON, a CLI cut off, a run that ended
                      there) is not taken for one that never went through, and neither is one the service
                      answered with an error, because an error does not say that nothing was made (a 5xx after
                      the work was done) and which codes are certain refusals is from memory. With such a call
                      on record and no id, the step's listing decides: a name there that neither the baseline
                      nor the state knows, and the teardown is refused (nothing-to-read); none, and the record is
                      taken back on that one read. No record with a call on it is taken back unread. One read
                      may be behind what was just made (not established for the real listing): `apply` reads that
                      listing again before it creates such a step, and refuses while it holds a name neither the
                      baseline nor a state knows (listed-not-ours).
  recover STEP        put the certificate's id back into a state that lost it, from a reply file the runner itself
                      wrote under this state directory: never a typed id. Printed and approved like a step; reads
                      only. The id is recorded only when exactly one certificate the replies name stands in the
                      account, holds its own reply's PEM, is not in the baseline, and (once the attachments are
                      recorded) is attached to the twin's thing.
  verify-gone [STEP]  read-only: every recorded resource read by name is not found, every listing less the
                      baseline is empty, and a tag query finds nothing. None of the three sees a named shadow:
                      their check is in `teardown`, before the thing goes. A listing that says there is more (a
                      token, a flag) is refused here as in every read: half a listing is not judged. A step that
                      has no read at all (no id in the state) is said so, never "not found", and is not settled
                      while the state records it as made.
  branch-scan         each literal of the state searched in the files git tracks or does not ignore, in
                      the history's patches and in its commit messages. The one command that runs git.
  exit-checks         The read-only checks, each reduced to a count or a shape, redacted into a capture directory.
                      config_keys_outside_the_cockpit admits config reported `cockpit_last` (the connector's
                      clear): an object of settable keys, each one of the six reasons; anything else in it counts.
                      It admits pi5_image_id and pi5_result too, the Pi 5's update outcome as the Orin's updater saw it.
                      With TWIN_WISH=1 it admits `cockpit_decided` and `orders`, and each car whose `wish-shadow` is on record
                      has two rows more: what stands in `wish`, and whether the car is changed over (its connector reports that
                      it reads `wish`, and no order is left in `config` desired).
  push                an image into the twin's repository sdv-twin/<app> by digest (--app NAME --version X.Y.Z --arch
                      arm64 --store-id ID --config-digest CFG [--docker PREFIX] [--approve push:HASH]). It prints its render
                      (the repository, the tag <version>-<arch>, the store ID, the config digest, docker's prefix, the CLI's two
                      calls) and its hash, and is refused without the approval, or while the step ecr-repository is not
                      recorded as made and proven. Then, before anything is tagged: the config digest proved from a `docker
                      save` stream (the store ID's blob hashes to it and is one platform's manifest, an index is refused; the
                      config blob hashes to the digest given; the config is linux/<arch>); and an image with no other name than
                      the registry's reference is refused before anything is tagged (docker image inspect: the tag goes by `docker
                      rmi`, which removes an image whose only name it is). Then the store ID tagged; `aws ecr
                      get-login-password` piped into `docker --config <a temporary directory> login --password-stdin`, the
                      password on no argv, in no reply file and in no file but that directory's, which is removed in a
                      `finally` with the tag; the push recorded in the state before it is sent (status `sending`, in `pushes`:
                      the tag, the store ID, the config digest); the push; `describe-images` by the tag must give the store ID
                      as imageDigest, and the record is then `pushed` with the manifest digest. A push that ended in an error
                      stays `sending`, one whose read-back failed or gave another digest `unverified`: either may have put the
                      image, and `status` lists every push that is not `pushed`. Docker's
                      words are never printed: they name the registry, which holds the account. The prefix is split as a POSIX
                      shell splits words; for WSL's docker (wsl.exe -d Ubuntu-24.04 -- docker) the temporary directory is
                      given as /mnt/<drive>/...
                      push --statement FILE --store-id ID [--docker PREFIX] [--approve push:HASH] is a release
                      statement's push into sdv-twin/releases, under the tag rel-NNNN (a test statement's test-NNNN), the
                      statement's own sequence in at least four digits: read from FILE (as sign_release.py wrote it: canonical,
                      of the format sdv-ota-release/1), never typed; the statement.sig beside FILE is read with it (64 bytes),
                      never verified. It takes none of the app's four arguments (push-form). It is refused when the state records
                      that tag pushed, or another statement, signature or image under it (statement-tag-used), and when the
                      repository holds the tag (statement-tag-taken, one read after the approval, which it does not spend), and
                      while ota-repositories is not recorded as made and proven; a push of the same statement and image that
                      ended sending or unverified is taken up again by that read: sent when the tag is absent, recorded as pushed
                      when the tag holds the store ID. The image is proved from its save stream before anything is tagged: one
                      platform's manifest, linux/arm64, no Entrypoint and no Cmd, and its layers holding the statement file's bytes
                      and the statement.sig beside it, and nothing else. Then as an app's push; the record adds both sha256s.
                      Beside the push's record, under the same key, the state's `statements` holds the statement's
                      image_id, kind, sequence and sha256, written once the image is proved, before the tag: what `select`
                      reads (a push recorded without one is no statement select takes). The push's record keeps
                      its own fields: a statement is pushed when pushes[key] is `pushed` and statements[key]'s statement_sha256
                      is pushes[key]'s; its image_id, kind and sequence are read from statements, never from the push's record.
  ecr-config --out F  the pulling host's one root-only file, for sdv/cloud/ecrlogin.py and the updater's
                      --registry-file: credential_endpoint (describe-endpoint for iot:CredentialProvider), role_alias, region
                      and registry, as JSON, outside every work tree, mode 0600; nothing of its content is printed. Refused
                      while the step role-alias is not recorded as made and proven.
  export-car, erase-car [--car K]
                      everything held about one car (car_data.py): copied to this PC as JSON and CSV, or erased: its rows in the
                      bucket, its shadows, the query results, the raw replies and the values of its orders here. A car that is torn
                      down is named by --thing NAME, held to the names this state recorded. The first call only reads, prints what it
                      found and a hash; the second takes --approve and the same --until. An object that mixes cars is written back
                      without this car's rows, which needs TWIN_ERASE=1 and the managed policy it renders.
  spend               read-only, the twin-only budget's spend against the monthly cap. It sends the caller's read,
                      `budgets describe-budget` and one `ce get-cost-and-usage` (the month to date, UnblendedCost, under the twin's
                      tag, by service), and nothing else. It prints the budget's state and approved render, the period and the
                      cap, the actual and its share of the cap, the forecast, when the budget was last changed, the cost by
                      service under the tag, the twin's services not seen under it, and a verdict in four bands (50, 80 and 100 %
                      of the cap, design values). It refuses, each by its name and with no value: the step budget not recorded
                      `verified` (budget-not-verified, before any call), a render that is not the one the budget was approved
                      under (budget-render-moved, before any call), a budget that reads otherwise than its render
                      (budget-differs), an amount not in USD (spend-not-usd), an amount that is no decimal string
                      (spend-amount-malformed), a reply that says there is more (listing-incomplete). It never prints the
                      account, the budget's or the policy's name, the notice address, an ARN or any other value of the names file.
  cockpit-desired     One cockpit key into the desired state of the `config` shadow, or of `wish` once the car's `wish-shadow`
                      step is made (THE ORDERS' SHADOW, below; `--shadow-name` then says so too) (--key KEY (--value V | --clear) [--car K]
                      [--approve cockpit-desired:HASH]). Refused before anything is printed: a key not in the cockpit table
                      (cockpit-key-unknown; sdv/aaos/cockpit_table.py, loaded by its file), one of config's four own keys
                      (cockpit-key-is-config), a report-only key, the speed display units or a rear area
                      (cockpit-not-settable), and a value not of the key's kind (cockpit-value-refused): an enum a decimal or
                      0x code of its configArray, a bool `true` or `false`, a temperature a decimal on the grid, never
                      rounded. Refused too, before anything is printed: under --rehearsal (cockpit-desired-rehearsal: the
                      rehearsal's thing has no `config` shadow, and its teardown would leave one), and when the thing's step
                      is not on record as made, `thing` for the twin, `fleet-thing-K` for car K (cockpit-needs-thing); go-live
                      need not be, as a write while the car is away is one of its cases. Then printed like a push: the thing
                      (the twin's, or fleet car K's), a line saying a first write makes the `config` shadow, the payload
                      {"state": {"desired": {KEY: value or null}}}, one key and nothing else, the one call `iot-data
                      update-thing-shadow --shadow-name config` with the payload's file under <state>/replies, and its
                      render hash; written only with --approve cockpit-desired:HASH (one printing, one write) after the
                      operator role's identity, on record in the state (`cockpit_desired`: key, value, car, time, status)
                      before it is sent, its reply printed through the redactor. It never writes rate_hz, paths, image_id
                      or scenario. The operator role's existing grant on the prefix's things covers the call: no IAM change.
                      `cockpit_last` (the reasons the car's connector reports) is no key of the table: cockpit-key-unknown.
  select --image-id ID the one image_id a car installs, into the desired state of `config`, or of `wish` as above ([--car K] [--approve
                      select:HASH]); cockpit-desired's form. Refused before anything is read or printed: an ID not sha256: and
                      64 lower-case hex digits (select-id-form), and under --rehearsal (select-rehearsal). Refused before
                      anything is printed: a car the names file gives no thing (select-car-unknown), the thing's step not on
                      record as made, `thing` or `fleet-thing-K` (select-needs-thing), and an ID that no statement push the
                      state records `pushed` in sdv-twin/releases names by the image_id its `statements` note holds, the note
                      of that very statement (select-unsigned: the board would refuse it at the statement, and a selection of
                      an unpushed image is an operator's slip). A push on record as sending or unverified, one
                      recorded without its `statements` note, and the statement image's own digests never match. Then printed like
                      cockpit-desired: the thing, the statement record(s) naming the ID (key, kind, sequence), the payload
                      {"state": {"desired": {"image_id": ID}}}, image_id and no other key of config, the one call `iot-data
                      update-thing-shadow --shadow-name config` and its render hash, which covers the ID, the car and the
                      statement records it stands on; written only with --approve select:HASH (one printing, one write) after
                      the operator role's identity and the breaker read as armed, every breaker alarm there, not in ALARM and
                      with its actions enabled (select-breaker-not-armed, which spends no approval), on record in the state
                      (`select`: image_id, car, time, status) before it is sent, its reply printed through the redactor; a
                      write the service refused is recorded `failed` (select-failed). There is no --clear: a release is
                      withdrawn by a newer statement. A pushed statement of the same kind with a higher sequence naming another
                      image is said in the printing: a board past this statement's sequence takes the image only by a newer
                      statement naming it. select stands on the state's record of the push, not on the registry: a statement
                      the lifecycle rule expired, or a repository torn down since, still reads as pushed.

THE DEVICE POLICY'S SIZE. Every render of a device policy, the twin's and each fleet car's, is held to AWS's IoT
policy quota: its length without white space at most IOT_POLICY_MAX_CHARS, 2048 characters (the IoT Core quota page,
"Maximum policy document size", white space not counted, not adjustable), else document-refused:<id>. So the real
names are checked where they are read. The count is the compact JSON's: no white space outside the strings, and any
inside a string counted (the device policy holds none).

WHERE THINGS LIVE. NOTHING OF THIS IS IN A WORK TREE, and a path inside one is refused: found by walking
up for .git, never by running git.
  <state>/names.env        the chosen names, the account, the profile, the thresholds file's path (.env.example
                           is the tracked template). A TWIN_* variable of the environment wins over the file;
                           TWIN_NO_NAMES_FILE=1 keeps the file unread (the tests' switch). An unknown TWIN_* key is
                           refused in both. TWIN_REGION is any region but ONE: us-east-1 is refused where the names
                           are read, by the key and never by the value (names-region-not-taken). The bucket's
                           create passes a LocationConstraint, which the service refuses for that region, and one
                           read of the exit's checks goes through it as a second region.
  <state>/trip-by-hand.txt the manual stop's four calls with this twin's own values, UNREDACTED: a trip's first act
  <state>/literals.json    what the redactor takes out (sdv/cloud/redact.py)
  <state>/state.json       what each step did, the facts a reply gave (the certificate's id), and, as salted
                           fingerprints, the names it was made under (BOUND_NAMES); also the pull
                           certificate's id, the pull role's fingerprint once a pull step is recorded and the pull
                           thing's once pull-thing is (LATE_BOUND), and `pushes` (each tag's latest push: its store
                           ID, config digest and status, and its manifest digest once `pushed`)
  <state>/baseline.json, approvals.jsonl, salt, replies/ (every raw reply), rehearsal/ (the rehearsal's own state)
  <render>                 the rendered documents and plan.json; <state>/render unless --render names another

THE CALLER
  Every command that sends a call reads the caller's identity first (sts get-caller-identity) and is refused unless
  it is an assumed session of the operator role the names file names, in the names file's account. That holds for
  the commands that only read as for the ones that write: baseline, status, restore, verify-gone, exit-checks, an
  owner-made step's reads, a teardown's reads. A profile is repointed in the CLI's own configuration without any
  approval, and a read that another account answers is a wrong verdict on this one. `trip` alone is held to the
  account only, and goes on when the identity cannot be read at all: whoever may invoke the function may stop the
  twin. The runner itself sends nothing but that one read until it was made (caller-not-read).

THE NAMES A STATE WAS MADE UNDER
  A state says that a step was made; the render that deletes it is printed with every name masked. So the state
  holds the account, the region, the prefix, the thing and the bucket's suffix it was made under, and with them
  the operator role, the profile and the notice's switch (BOUND_NAMES), and under any other value every command is
  refused by the key's name (names-changed), never by a value: the same redacted render would otherwise go to a
  resource this state never made, or under a role no approval named. ONE EXCEPTION: `trip` is not held
  to the role or to the profile. Under another of either it goes on, under the profile the names file gives now, and says
  so; a profile renamed while the twin is live does not cost the one-command stop. The same holds for the bucket's
  suffix and the notice's switch, of which no call of a stop is made. Under another account, region, prefix or thing a
  trip is refused like every command, with its file of the four calls written first. When nothing is recorded as standing,
  `literals` and then `baseline --again` take new names, with a baseline of their own and no step recorded; an
  approval printed under the old role or profile is none under the new (both are in the render's hash).
  Row 19's three keys are not bound (they are given while the twin stands): once its alarm is recorded as made, its
  steps stay in the table whatever the names file says, and are refused by the missing key's name.
  THE SALT. The fingerprints and every render's hash are salted with <state>/salt. With that file gone and names
  recorded, every command is refused as salt-missing. The way back: the file from a copy of the state directory;
  or, knowing that the names file is the one the state was made under, the entry `names` taken out of state.json
  (and of rehearsal/state.json), after which the next write records the present names under a new salt and every
  render is printed again.

THE IMAGE TRANSPORT
  NOTHING OF IT IS THERE UNTIL ITS KEY IS: with TWIN_ECR unset or 0 and no TWIN_PULL_ROLE, every render, hash, `status` and
  `exit-checks` is the one the twin stands on (tests/test_sdv_cloud.py holds each step's render
  to the baseline recorded without it).
  TWIN_ECR=1 adds two steps after every step of the twin's, so that a teardown removes them first: `ecr-repository` (row B2;
  one repository per app, sdv-twin/<app>, tags IMMUTABLE, AES256 given explicitly, the twin's tag, no scanning configuration,
  never a repository policy; one that is there and not ours is refused) and `ecr-lifecycle` (one rule, priority 1, any tag
  status, the newest LIFECYCLE_KEEP images kept). A repository is deleted only once it holds no image (no --force): emptying it
  is by hand. TWIN_PULL_ROLE adds the Orin's pull identity: `pull-role` (row B1, the owner's kind: trusted by the
  credential provider alone, for this account and the role alias; GetAuthorizationToken on * and BatchGetImage and
  GetDownloadUrlForLayer on the twin's repositories, nothing else), `role-alias` (sdv-twin-ecr-pull, the pull role, 3600 s),
  `pull-policy` (<prefix>-ecr-pull: iot:AssumeRoleWithCertificate on that alias, nothing else), `pull-thing` (only with
  TWIN_PULL_THING), `pull-certificate` (from TWIN_ORIN_CSR, INACTIVE, written to TWIN_ORIN_CERTIFICATE_OUT), `pull-attachment`,
  and the actions `pull-active` and `pull-inactive`, each run by its own printed hash. A state that records one of these steps
  keeps it in its table whatever the names file says, as row 19's. TWIN_ECR follows that table: TWIN_ECR=0 takes effect only once
  no ECR step stands; while one does, the operator policy keeps its ECR grants, `plan` push's calls and `exit-checks` its ECR
  rows. The pull role is BOUND ONCE RECORDED (LATE_BOUND), not with a state's first write: a state made without the image transport
  records no fingerprint of it. It is then held while any pull step is on record, the owner's read of the role and a record taken back as
  stale among them: twinctl never deletes the owner's pull role, so once `apply pull-role` has read it the binding stays for good,
  as TWIN_OPERATOR_ROLE's does, and the way out is the twin's own (`literals` and `baseline --again` once nothing stands).
  TWIN_PULL_THING is BOUND ONCE `pull-thing` IS RECORDED, and held while that step is on record: the attachment's detach and the
  certificate's teardown read the thing by that name. `trip` is held to neither.
  The operator role's policy gains the image transport's grants only with their keys (templates/operator-role-policy-ecr.json and
  -pull.json, merged into the one document the owner makes the role from); with TWIN_ECR=1 its Deny names ECR Public's writes in
  place of ecr-public:*, so that the exit can read that ECR Public holds nothing. The wildcard exceptions gain the twin's
  repositories and the pull role's token on *, and nothing else.
  THE PULLS HAVE A CUT OF THEIR OWN, on wherever `pull-attachment` stands: the function's environment names the pull certificate in
  TWIN_PULL_CERTIFICATE_ARN (breaker_pull()), `pull-alarm` counts the board's pulls of a day, and that alarm sets the pull
  certificate INACTIVE and nothing else: a car in operation goes on. Every other trip cuts it too. It is no alarm of the breaker's set
  (breaker_alarm_keys()), so a pull trip that was a mistake holds back no restore, selection or go-live. `pull-active` is refused until
  the alarm, the function's environment, its role and one proven pull cut stand (pull_block()). What the cut does not end: a
  registry token already given, and the role's credentials, each until it runs out.
  `status` knows two certificate sets: the function's lists are held to the cars' certificates and its pull variable to the pull one; an
  ACTIVE certificate outside the data set and the pull certificate fails; the pull certificate ACTIVE is said ("active: a board
  day") and is no failure while its cut stands. `exit-checks` adds, with TWIN_ECR=1, no repository policy on a sdv-twin/ repository, no registry
  policy, no replication or pull-through cache rule (the registry's scan type as a shape), nothing in ECR Public (read through
  us-east-1), and the repositories exactly the expected ones, IMMUTABLE, AES256; with TWIN_PULL_ROLE, the pull role, the alias
  and the pull policy as rendered and the pull certificate carrying the pull policy and no other.
  Does not demonstrate: the account configuration or a deployment; that the credential
  provider gives credentials to a certificate attached to no thing; that ECR answers a listing of every
  repository to a principal allowed DescribeRepositories on * (a listing names no repository, so no repository's ARN can hold
  it); which service name CreateRoleAlias passes the pull role to (the statement names the one role and no service); that a
  push from Docker's containerd store keeps the manifest's bytes (the read-back settles it); or that `aws ecr
  get-login-password` knows no skeleton (plan takes it so, from memory of the CLI's customizations).
  THE RELEASE REPOSITORIES: TWIN_ECR=1 adds two more steps right after ecr-lifecycle, and before the pull
  steps: `ota-repositories` (sdv-twin/releases, for the release statements, and sdv-twin/pi5-payload, for the Pi 5's payload; each
  as ecr-repository makes the app's: IMMUTABLE, AES256 given explicitly, the twin's tag, no repository policy, refused when there
  and not ours, its teardown refused while one holds an image) and `ota-lifecycle` (the payload's the same one rule, the newest LIFECYCLE_KEEP
  kept; the statements' one rule on the test- tags alone, the newest LIFECYCLE_KEEP of them: a release's rel- tag never expires,
  since a board that was off takes the later ones in order). Steps of their own, so that ecr-repository and ecr-lifecycle keep
  the renders they were made from; TWIN_ECR follows them
  as it follows those. The operator role's policy does not move (its statement is on repository/sdv-twin/*), and neither does the
  pull role's. `exit-checks` expects the app's repositories and these two. The key alone does not add them while only the app's ECR
  steps stand: with TWIN_ECR=0 (the app's standing steps keep TWIN_ECR) they join the table, plan's reads and the exit's set
  only once one of them stands, so such a state's outputs are the ones without these steps. Does not demonstrate: that the board
  finds a statement under its tag (ota-lite looks it up by the image's digest), or what the lifecycle rule does in the account.

THE FLEET: cars B (2) and C (3) beside the twin's own (car A)
  NOTHING OF IT IS THERE UNTIL ITS KEY IS: with neither TWIN_FLEET_THING_2 nor TWIN_FLEET_THING_3 every render and output is the
  twin's own, as before (the function's pins move with the breaker's source alone). A car's key adds its seven steps after every
  step, the image transport's included, car 2's before car 3's: fleet-thing-k, fleet-shadows-k (no create; approved with fleet-active-k, deleted
  before the thing by `teardown fleet-shadows-k`), fleet-certificate-k (from TWIN_FLEET_CSR_k, INACTIVE, its PEM to
  TWIN_FLEET_CERTIFICATE_OUT_k, held to the certificates' listing before its create, recoverable), fleet-policy-k (<prefix>-device-<k>,
  the device policy with car k's thing, held to topics.py's topics for it), fleet-attachments-k (the policy to the certificate, the
  certificate to the thing EXCLUSIVE_THING), and the actions fleet-active-k and fleet-inactive-k. A state that records a car's step
  keeps the car in the table whatever the names file says. Each car's thing is bound once the first of its steps is recorded
  (FLEET_BOUND, as LATE_BOUND's keys are); a fleet key's fault is refused by the key, never by the value; `trip` is held to none of them
  (in a stop a fleet key's fault, a fault between them or another binding is said, and the stop goes on).
  THE BREAKER'S SET is car A and every car whose fleet-attachments-k stands. It takes the function's environment (the certificates,
  the client ids, and each certificate's policies in their order: breaker.py's pairs), its time-out (30 s for car A alone, 45 s for
  two cars, 60 s for three, design values), the breaker role's three resources, reattach-policy, restore's calls and the stop's file. A car
  joining or leaving the set, a car's orders' policy and the pull certificate's attachment too, takes back every record that
  stood on it (the breaker role's `verified`, function-status, the dry trip, the alarm tests, reattach-policy and every
  fleet-active-j). A set change is refused while a fleet certificate reads ACTIVE
  (fleet-active-standing), while a code update is due (code-first; excepted the change back to the set the function names, a leave
  after which the function names a part of the set, and a teardown on a twin read as cut), and while the function's update is
  unsettled (still-updating). fleet-active-k's checks: every breaker alarm armed, the car attached, the function as read its render
  for the set with the recorded code and no code update due, the breaker role as read its render, function-status's last run `done`,
  and the dry trip's last record a cut of the whole set (its counts.policies among them). fleet-inactive-k needs the certificate alone
  and is refused by none of those. `status` holds the function's three lists to the set's, paired by position, and its time-out to
  the count of them; a set car's certificate ACTIVE is no failure only while that proof stands (the alarms armed among it), and in a
  trip's own status it is the cut that did not reach it. The stop's file keeps each fleet car's three calls also where the state
  cannot be compared with the names file, its certificate then a slot as the twin's is.
  A fleet policy or certificate the function's environment names is not torn down (fleet-still-covered) unless the
  twin is read as cut; `restore` and go-live's checks are refused while the environment names what is not found (fleet-named-gone).
  `restore` never makes a fleet certificate ACTIVE. Does not demonstrate: anything in the account (IAM's reading of either role,
  IoT's three exclusive attachments), what the service answers to the configuration update, any timing.

THE LINK-LOST NOTICE
  NOTHING OF IT IS THERE UNTIL ITS KEY IS: without TWIN_LINK_LOST, or with 0, every render, hash and the table's order are as
  before. TWIN_LINK_LOST=1 (it needs TWIN_NOTICE=1) adds two steps at the table's end: `link-lost-rule`, a second topic rule, on
  the lifecycle event the service itself publishes when the thing's client is disconnected, which takes a lost link only
  (link_lost_sql()) and puts one line of it into the twin's own stream under the rule role there is; and `link-lost-alarms`, two
  alarms of that rule's action, one or more in five minutes, missing data not breaching, to the notice topic and never to the
  breaker: `link-lost` on Success, and `link-lost-failed` on Failure (a link was lost and its line was refused).
  WHAT ELSE MOVES. The rule role's trust names the topic rules that may take the role, each by its ARN: with the key it names both,
  and the owner changes the role by hand. Until the role, AS READ, admits the new rule, its step is refused (rule-role-short): the
  service would refuse the rule's action and nobody would be told. The two alarms are priced (priced_alarms()), so the thresholds
  file is one derived for them, the five breaker alarms take its numbers in place (`update-alarms`), and the step of the two alarms
  is refused until they have (alarms-not-rendered).
  A TRIP LEAVES THIS RULE ENABLED: the breaker acts on the telemetry rule alone. Its path into the stream is closed all the same: it
  hears of the one client only, and with the certificate INACTIVE and the policy detached that client does not connect again, so
  no further event of it comes. The trip's own cut may be one last event: DeleteConnection's reason is left out, but whether the
  certificate step before it closes the connection first, with another reason, is not known. A trip may therefore send this
  notice too.
  TWIN_LINK_LOST=0 takes effect once neither step stands. Does not demonstrate: anything of the account (that the service sends the
  event as documented, how late, that it presents the rule's ARN to the role, or that the metrics carry these dimensions).

THE TWIN-ONLY BUDGET AND ITS READ-BACK
  NOTHING OF IT IS THERE UNTIL ITS KEY IS: without TWIN_BUDGET, or with TWIN_BUDGET=0, every render, hash, the table's order, `plan`
  and the operator role's inline policy are as before. TWIN_BUDGET=1 adds two steps of the owner's kind right after the operator
  role's, so that a teardown reaches them last and deletes neither: `operator-budget-policy`, the operator role's managed policy (its
  name the role's with -budget-read; templates/operator-budget-policy.json: budgets:ViewBudget on the twin's budget,
  iam:ListAttachedRolePolicies on the operator role, iam:GetPolicy and iam:GetPolicyVersion on itself, ce:GetCostAndUsage on *, reads
  only), which the owner makes from the render and attaches; and `budget`, the monthly cost budget <prefix>-twin of the monthly cap
  (templates/budget.json: unblended, credits and refunds left out, one tag filter on the twin's cost-allocation tag; and
  templates/budget-notifications.json: three ACTUAL alerts at 50, 80 and 100 % to the notice address, no forecast), which the owner
  makes by the one CLI line `apply budget` writes into <state>/budget-by-hand.txt (unredacted; its place is printed, its content
  never), and which is HELD BY ITS HASH: `apply budget --approve budget:HASH` reads it back as the operator role, one printing one
  run, and records `verified` with the approved hash only when every field reads as rendered (each field that differs named by its
  field, never by its value). `apply operator-budget-policy` records `verified` only when the document is the render AND the operator
  role's attached managed policies are this one alone (another attachment is named by its count); its read denied means the
  policy is not attached, and is said so. The operator role is granted no write of Budgets, IAM or Cost Explorer: no call of twinctl
  writes to any of them. Every `budgets` and `ce` call carries --region us-east-1 and every `budgets` call --account-id. The key is
  BOUND ONCE RECORDED (BUDGET_BOUND, as LATE_BOUND's keys are), and the stop is held to it no more than to those. `plan` holds the
  calls to the inline and the managed render as one set, and gives the owner's line by hand to the CLI too, holding it to neither
  policy (it is the owner's, under the owner's identity). `status` says each step in state words only, and reads neither in a
  trip's proof; `teardown` names both as the owner's to remove by hand; `verify-gone` reads each by name (the budget also when a
  render of it was printed since its last record) and records it deleted once read as gone, the budget first. Does not
  demonstrate: anything of the account (what Budgets, IAM and Cost Explorer answer, whether the tag catches the twin's cost: an
  untagged resource's cost, IoT's messaging among the likeliest, is outside it), the bill, or the spend as it happens (Budgets
  follows billing data at least once a day). The forms of the calls are the AWS CLI's own service models' (2.35.1) and its
  examples', read offline; what the models do not settle is from memory.

THE ORDERS' SHADOW (`wish`)
  A device reports into `config`. TWIN_WISH=1 moves the operator's orders to the named shadow `wish`, which the device may only read.
  NOTHING OF IT IS THERE UNTIL ITS KEY IS: without TWIN_WISH, or with TWIN_WISH=0, every render, hash, the table's order and every
  command are as before. The key is BOUND ONCE RECORDED (WISH_BOUND), and the stop is held to it no more than to the others. Two
  steps per car, after every other step: `wish-policy` (`wish-policy-<k>`) makes <prefix>-device-wish (<prefix>-device-<k>-wish)
  and attaches it to the car's certificate beside the device policy, which is not touched: publish to the shadow's get, subscribe to
  and receive the get's two answers and the delta, held to topics.py's own lists; no connect, no update, no delete. `wish-shadow`
  (`wish-shadow-<k>`) makes the shadow with the connector's default rate and nothing else. What stands in `config` desired is NOT
  copied: every order is given anew. From that step on, `cockpit-desired` and `select` write that car's `wish`; before it, and
  once it is torn down, `config`; while the step is on record as anything else they are refused (`orders-shadow-unsettled`). A
  teardown of a step waits for the wish steps that stand on it, and theirs only for each other: a car goes back by tearing down its
  `wish-shadow`. The breaker is as it was: it sets the certificate INACTIVE, deletes the connection and detaches the device policy,
  which holds the only right to connect. Does not demonstrate: IoT's evaluation of the two policies together, how long an attached
  policy takes to hold, or that a car's connector reads `wish` (SDV_TWIN_ORDERS, sdv/connector): a car whose connector does not gets
  no new order. exit-checks and twin_view.py read what the car says of it (`orders` in `config`
  reported): its own word.

A RECORD DOES NOT OUTLIVE WHAT IT STOOD ON
  An action's `done` (the dry trip, an alarm's test, the policy attached again) and an owner-made step's `verified`
  are records of the function, the certificate, the alarms as they were then. When a step is deleted or made anew,
  every such record that stands on it, directly or through other steps' needs, becomes `stale`, and a step that
  needs it is refused (step-needs) until it was applied again: go-live does not pass on a dry trip another function
  ran, and the function is not created on a role that was read against another certificate.
  An action's `done` is the record of its LAST run, not of one run among several. Applied again, a run that does not
  come to its end (a call that fails, an invoke that ends in a function error, a reply that cannot be read) takes the
  earlier record back to `stale`, with every record that stands on it, until the action was applied again and ran to
  its end. A first run that fails leaves no record, and an approval refused before anything was sent changes none.
  A manual `trip` whose invoke ends in a function error takes the dry trip's `done` back the same way: it is a run of
  the same invoke, and it showed that the function, as it is now, does not run to its end. An invoke the service
  refused changes no record, and a trip that ran clean puts none back: `apply dry-trip` does.

THE APPROVAL
  THE SCRIPT CANNOT TELL WHO TYPED AN APPROVAL. It checks these things only: the approval names this step, its
  hash is the hash of the render as it is now (calls and documents, salted with a value that never leaves the
  state directory), that render was printed before, and it has let no run of calls through since it was last
  printed (a render that did not change has the same hash: create, delete, create is three printings). The rule
  stays outside the script: --approve is given for a step only after the account's owner said yes to that step.
  THE FILES A CREATE UPLOADS (the function's zip, the certificate's signing request) are covered by their CONTENT,
  not by their path: the file's sha256 is in the render's hash, is printed with the render and is recorded in the
  state when the step is made. A file replaced after the printing is another render, and its approval is refused.
  The function is then held to the recorded hash (CodeSha256), whatever lies at the path later. What is not held:
  the file is read once for the hash and again by the CLI within the one run that sends the call; for the zip the
  read-back catches a change in between, for the signing request nothing does.

WHAT IS PRINTED
  Everything goes through the redactor: the literals first, then every shape the scanner knows. A line the
  redactor refuses is withheld and its refusal printed in its place. No refusal of this file holds a value of the
  names file or of a reply. The unredacted documents are in the render directory, for the owner to read there.
  THE REGION IS NO LITERAL OF THE DRIVER'S: the redactor does not treat a region as an identifier, so the one document
  that holds nothing else (the bucket's location, at `apply bucket` and `teardown bucket`) prints TWIN_REGION's value.
  An owner who keeps it off the terminal adds a kind `region` with that value to <state>/literals.json by hand:
  `twinctl literals` keeps a kind that is not its own, every command then prints `<region>`, and a stop whose literals
  file is behind (another role or profile) still takes the kinds the file holds (stop_literals()).

ENCODED REPLY FIELDS
  No call ever asks a function's invoke for its log tail: FORBIDDEN_OPTIONS is checked on every argv before it
  runs. ENCODED_REPLY_FIELDS is the one list of reply fields that carry encoded text; a reply that holds one is
  refused before anything of it is copied into a capture, and only the replies of COPIED_REPLIES are ever copied.
  Of a function error only its kind goes into a capture, unless its message is the function's own in its own sentence
  forms: the rule of the terminal, held for the copy (captured_payload()).
  A refusal of the redactor for encoded text is a stop, not a retry: the reply stays in the state directory.
  What that second line does not see: a block under 64 characters or wrapped under 64 columns, the URL-safe
  alphabet, hex, text encoded twice.

EXIT STATUS  0; 1 a refusal or a check that failed; 2 a command line that cannot be read; 3 a render was printed
and nothing was done (no approval was given).

Does not demonstrate: that a call is authorised, that a name is free, that IAM accepts a role at once, or what a
call costs. Every reply shape this file reads, every error code it takes for "not found", every IAM action and
ARN form in the templates is written from memory of the documentation and is held by the tests to a stub only;
what the service accepts is seen in the account, not here. The breaker function is sdv/cloud/breaker/breaker.py: its handler
(breaker.handler) and the four variables of its environment are the ones this file renders and holds, and the
stand-in the tests drive runs that file's handler out of the zip. What the real function does in the account, and
what its runtime's SDK holds, is first seen at the function status and dry-trip checks.
"""
from __future__ import annotations

import argparse
import ast
import base64
import contextlib
import copy
import datetime
import decimal
import fnmatch
import hashlib
import importlib.util
import io
import json
import os
import re
import shlex
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import traceback
import types
import urllib.parse
import zlib
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, NamedTuple, NoReturn, Optional, Sequence, Set, Tuple

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
TEMPLATES = HERE / "templates"


def _by_file(name: str, path: Path) -> Any:
    """A module of this repository by its file, leaving no bytecode beside it."""
    spec = importlib.util.spec_from_file_location(name, str(path))
    if spec is None or spec.loader is None:
        raise RuntimeError("a module twinctl needs is not where it reads it from")
    mod = importlib.util.module_from_spec(spec)
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = saved
    return mod


REDACT = _by_file("_sdv_cloud_redact", HERE / "redact.py")
TOPICS = _by_file("_sdv_connector_topics", REPO / "sdv" / "connector" / "topics.py")
CAR_DATA = _by_file("_sdv_cloud_car_data", HERE / "car_data.py")
COCKPIT = _by_file("_sdv_aaos_cockpit_table", REPO / "sdv" / "aaos" / "cockpit_table.py")

EXIT_OK, EXIT_REFUSED, EXIT_USAGE, EXIT_SHOWN = 0, 1, 2, 3

REGION_DEFAULT = "eu-central-1"
# THE ONE REGION THE TWIN IS NOT WRITTEN FOR, refused where the names are read (names-region-not-taken). The bucket's
# create passes a LocationConstraint of the twin's region, which the service refuses for this one, whose buckets take
# none (the S3 CreateBucket example page). And the account's Block Public Access is read a second time THROUGH this
# region (_b_other(), exit_checks()), a read written for a twin that lives in another one.
GLOBAL_REGION = "us-east-1"
TAG_KEY = "dualvm-twin"
IOT_LOG_GROUP = "AWSIotLogsV2"                 # the service's own name for its log group
SHADOWS: Tuple[str, ...] = tuple(TOPICS.SHADOWS)
WISH_SHADOW: str = TOPICS.WISH_SHADOW          # the operator's orders, with TWIN_WISH: no device policy lets a device write it
REHEARSAL_SHADOW = "rehearsal"
# AWS's IoT policy quota (the IoT Core quota page: "Maximum policy document size", 2048 characters, white space not
# counted, not adjustable), and the `config` shadow's keys: its four desired settings, the status record's own reported
# key, and the cockpit keys beside them (the twelve of sdv/aaos/cockpit_table.py and cockpit_link)
IOT_POLICY_MAX_CHARS = 2048
CONFIG_DESIRED_KEYS = ("rate_hz", "paths", "image_id", "scenario")
CONFIG_REPORTED_KEYS = CONFIG_DESIRED_KEYS + ("result",)
CONFIG_PI5_KEYS = ("pi5_image_id", "pi5_result")          # reported only: sdv/connector/status.py's PI5_KEYS (a test holds them equal)
COCKPIT_KEYS: Tuple[str, ...] = tuple(e.key for e in COCKPIT.ENTRIES)
COCKPIT_LINK = "cockpit_link"
# The connector's clear writes config reported `cockpit_last` {settable key: reason}; the six reasons are a literal
# here (twinctl loads cockpit_table.py by file but cannot load cockpit_rule.py so), held to cockpit_rule.OUTCOMES by a test
COCKPIT_LAST = "cockpit_last"
COCKPIT_DECIDED = "cockpit_decided"            # with the orders in `wish`: {settable key: the decided wish's mark}
DECIDED_MARK = re.compile(r"[0-9]{1,19}-[0-9a-f]{16}")          # sdv/connector/cockpit.py, decided_mark: its stamp and its value's digest
ORDERS_KEY, ORDERS_WISH = "orders", "wish"     # reported by a connector that takes its orders from `wish` (sdv/connector/wish.py)
COCKPIT_SETTABLE = frozenset(e.key for e in COCKPIT.ENTRIES if e.settable)
COCKPIT_REASONS = ("superseded_local", "not_allowed", "out_of_range", "expired", "apply_failed", "busy_scenario", "not_standing")
COCKPIT_STEP = "cockpit-desired"
SELECT_STEP = "select"                         # the config shadow's desired image_id
PROVISIONAL_CERT_ID = "0" * 64                 # stands in a render until the certificate exists; such a render is never applied
MIN_LITERAL = 8                                # a shorter literal cuts into records that only happen to hold it
OFFLINE_ENDPOINT = "http://127.0.0.1:9"        # the discard port: nothing listens there
ALARMS_PRINCIPAL = "lambda.alarms.cloudwatch.amazonaws.com"
BREAKER_ALARMS: Tuple[str, ...] = ("bytes", "records", "shadow", "publish", "failure")
# THE COST ALARMS: what is metered and stands under none of the five. Counts of this file, not of the thresholds file, which prices none
# of them; tests/test_sdv_cloud_cost.py holds each over what the connector's own limits let through.
#   publish-rest  an hour's MQTT publishes that were neither taken by the rule nor accepted as a shadow update: the rejected and the
#                 oversized ones, and the gets. An hour, since the connector's gets come in short clusters that a count for 300 s would
#                 have to leave room for in every 300 s of the month
#   connects      an hour's MQTT connects and subscribe requests, both metered as messages
#   pulls         a day's image pulls from the repositories that hold images, at the most two counted for one (an index and its
#                 manifest). It cuts the pull certificate alone (breaker.py's one exception), so it is no BREAKER alarm of the cars:
#                 its state holds no restore and no go-live
COST_ALARMS: Tuple[str, ...] = ("publish-rest", "connects")
PULL_ALARMS: Tuple[str, ...] = ("pulls",)
MATH_ALARMS: Dict[str, Tuple[str, int, int]] = {            # the expression, the period in seconds, the threshold (a count)
    # every term that may have no data point goes through FILL, so that a flood of one kind alone does not empty the sum
    "publish-rest": ("m1 - FILL(m2, 0) - FILL(m3, 0)", 3600, 106),
    "connects": ("FILL(m1, 0) + FILL(m2, 0)", 3600, 3450),
    "pulls": ("FILL(m1, 0) + FILL(m2, 0)", 86400, 40),
}
MATH_SIGNS: Dict[str, Tuple[int, ...]] = {"publish-rest": (1, -1, -1), "connects": (1, 1), "pulls": (1, 1)}      # the same sums, term by term
PULLED: Tuple[str, ...] = ("hard-brake-hazard", "pi5-payload")      # the repositories whose images are large; a release statement is not
# THE DATA SINCE A CUT (alarm_data()): an hour's or a day's alarm keeps ALARM long after the cause is gone, since no new data point
# replaces the old one. What came since is judged in its place: from GRACE_S after the change to GRACE_S before now, at least WINDOW_S of it
GRACE_S = 120
WINDOW_S = 600
RETENTION_DAYS = 30
HANDLER = "breaker.handler"                    # the zip's one entry is breaker.py, its function `handler`
BREAKER_SOURCE = HERE / "breaker" / "breaker.py"
ZIP_ENTRY = HANDLER.split(".")[0] + ".py"       # the entry's name and the handler agree, or the function fails at its first invoke

# THE ACCOUNT SIDE OF THE IMAGE TRANSPORT. Every name a pulling host sees is a
# fixed design value, with no value of the names file in it: the repositories' namespace and the role alias.
ECR_NAMESPACE = "sdv-twin"
ECR_APPS: Tuple[str, ...] = ("hard-brake-hazard",)  # one repository per app: sdv-twin/<the manifest's name>
ROLE_ALIAS = "sdv-twin-ecr-pull"
ROLE_ALIAS_SECONDS = 3600                       # the provider's default and the role's least maximum session
LIFECYCLE_KEEP = 10                             # a design value: v1-v3 of a few apps fit, and the rule expires the oldest beyond it
ECR_STEPS = ("ecr-repository", "ecr-lifecycle")
# The release statements' repository and the Pi 5 payload's, beside the apps'. They are no apps: `push --app` takes neither;
# a statement goes into sdv-twin/releases by `push --statement`, and the payload has no push
ECR_OTA: Tuple[str, ...] = ("releases", "pi5-payload")
RELEASES_REPOSITORY = ECR_NAMESPACE + "/releases"
OTA_STEPS = ("ota-repositories", "ota-lifecycle")
LINK_LOST_STEPS = ("link-lost-rule", "link-lost-alarms")      # THE LINK-LOST NOTICE: in the table with TWIN_LINK_LOST=1, or while one stands
LINK_LOST_ALARMS = ("link-lost", "link-lost-failed")
PULL_STEPS = ("pull-role", "role-alias", "pull-policy", "pull-certificate", "pull-thing", "pull-attachment", "pull-active", "pull-inactive")
PULL_ALARM_STEPS = ("pull-alarm", "pull-trip", "alarm-test-pulls")      # in the table with the pull steps, before pull-active
PULL_VARIABLE = "TWIN_PULL_CERTIFICATE_ARN"     # breaker.py's fifth variable, only while pull-attachment stands
PULL_UNCONFIRMED = "pull_certificate_id_unconfirmed"
# THE FLEET: cars B and C beside the twin's own thing, certificate and policy (car A), numbered as
# sdv/stack/fleet.py's instances. Each car's seven steps, by its number; its policy is <prefix>-device-<k>, made as <prefix>-device is.
FLEET_CARS: Tuple[int, ...] = (2, 3)
FLEET_STEP_FORMS = ("fleet-thing-%d", "fleet-shadows-%d", "fleet-certificate-%d", "fleet-policy-%d", "fleet-attachments-%d",
                    "fleet-active-%d", "fleet-inactive-%d")
# THE BREAKER'S TIME (design values, breaker.py's THE TIME IT HAS): the one-car twin keeps its 30 s, two cars have 45 s and three have
# breaker.py's FUNCTION_TIMEOUT_S; a call is counted at 2 s with one address per name, and 8 s are kept for the cold start and the
# log record. tests/test_sdv_breaker.py holds them equal to the function's own.
TIMEOUTS_S = {1: 30, 2: 45, 3: 60}
BREAKER_CALL_S = 2
BREAKER_RESERVE_S = 8
# The twin-only budget and its read-back. Its two steps, both the owner's to make by hand from their render; the file of the
# owner's one CLI line that makes the budget; the cost-allocation tag's name as Budgets' filter takes it (`user:` and the twin's
# tag key; the form `user:Key$value` is the AWS CLI's own example of create-budget, 2.35.1); the three alerts' thresholds in per
# cent of the cap and spend's verdict bands (design values); and the service names of the always-on set as Cost Explorer's
# SERVICE dimension words them, FROM MEMORY: no model holds a value of a dimension, so a name here that the reply words otherwise
# is listed as "not seen", and nothing is concluded from that line.
E3_STEPS = ("operator-budget-policy", "budget")
BUDGET_FILE = "budget-by-hand.txt"
COST_TAG = "user:" + TAG_KEY
BUDGET_ALERTS: Tuple[int, ...] = (50, 80, 100)
SPEND_BANDS: Tuple[int, ...] = (50, 80, 100)
VERDICTS = ("UNDER 50 %", "50 % OR MORE", "80 % OR MORE", "AT OR OVER THE CAP")
COST_METRIC = "UnblendedCost"                   # Cost Explorer's own word (its model's GetCostAndUsage Metrics), not UNBLENDED_COST
TWIN_SERVICES: Tuple[str, ...] = ("AWS IoT", "AWS IoT Greengrass", "Amazon Kinesis Firehose", "Amazon Simple Storage Service",
                                  "Amazon Athena", "AmazonCloudWatch", "AWS Lambda", "Amazon Simple Notification Service",
                                  "AWS Key Management Service", "Amazon EC2 Container Registry (ECR)")
# CostTypes as Budgets defaults them (its model's documentation of each member, 2.35.1): the render sets two of them, and the
# read-back holds every member to the render's value or to this one
COST_TYPE_DEFAULTS = {"IncludeTax": True, "IncludeSubscription": True, "UseBlended": False, "IncludeRefund": True, "IncludeCredit": True,
                      "IncludeUpfront": True, "IncludeRecurring": True, "IncludeOtherSubscription": True, "IncludeSupport": True,
                      "IncludeDiscount": True, "UseAmortized": False}
DECIMAL_TEXT = re.compile(r"-?[0-9]+(?:\.[0-9]+)?")
# Cost Explorer's amounts may also come in exponent form ("0E-10", "4.2E-7": FROM MEMORY, no model holds a value): taken
# for its per-service amounts only. Budgets' follow its model's NumericValue, which has no exponent
COST_TEXT = re.compile(r"-?[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]{1,3})?")
AMOUNT_MAX_DIGITS = 12                          # an amount of a trillion dollars or more is no amount of this twin: refused as malformed
E3_NOT_IN_A_STOP = "not read in a stop's proof"
# plan's stand-ins for what only a reply or the day gives: the policy's default version (IAM's form, v<n>) and a month
SAMPLE_VERSION = "v1"
SAMPLE_PERIOD = ("2026-01-01", "2026-02-01")


def fleet_steps(k: int) -> Tuple[str, ...]:
    return tuple(form % k for form in FLEET_STEP_FORMS)


def wish_steps(car: int = 0) -> Tuple[str, str]:
    """The two steps of the orders' shadow: the twin's own thing's (0) or fleet car `car`'s."""
    tail = "-%d" % car if car else ""
    return "wish-policy" + tail, "wish-shadow" + tail


WISH_STEPS: Tuple[str, ...] = tuple(s for car in (0,) + FLEET_CARS for s in wish_steps(car))


def function_timeout(cars: int) -> int:
    """The function's time-out for a set of `cars` cars, car A among them: the create call's and the read-back's."""
    return TIMEOUTS_S[cars]


def breaker_counted_s(variables: Any) -> int:
    """breaker.py's count of a trip on this environment: two calls for the rule, two for each certificate and for the pull certificate,
    one for each client id, for each detach and for each distinct policy's listing; each 2 s, and the reserve."""
    v = variables if isinstance(variables, dict) else {}

    def listed(key: str) -> List[str]:
        return [x.strip() for x in str(v.get(key) or "").split(",") if x.strip()]

    certs, named = listed("TWIN_CERTIFICATE_ARNS"), listed("TWIN_POLICY")
    own = named * len(certs) if len(named) == 1 else named
    calls = 2 + 2 * len(certs) + (2 if v.get(PULL_VARIABLE) else 0) + len(set(listed("TWIN_CLIENT_IDS")))
    calls += sum(len(x.split(":")) for x in own) + len({p for x in own for p in x.split(":")})
    return calls * BREAKER_CALL_S + BREAKER_RESERVE_S
# ECR Public's actions of the access levels Write, Permissions management and Tagging, as the Service Authorization Reference's
# page for ECR Public lists them (the AWS Service Authorization Reference): with TWIN_ECR=1 the operator role's Deny names these in
# place of ecr-public:*, so that its one read (DescribeRepositories, in us-east-1) can say that nothing is there.
ECR_PUBLIC_WRITES: Tuple[str, ...] = (
    "ecr-public:BatchDeleteImage", "ecr-public:CompleteLayerUpload", "ecr-public:CreateRepository", "ecr-public:DeleteRepository",
    "ecr-public:DeleteRepositoryPolicy", "ecr-public:InitiateLayerUpload", "ecr-public:PutImage", "ecr-public:PutRegistryCatalogData",
    "ecr-public:PutRepositoryCatalogData", "ecr-public:SetRepositoryPolicy", "ecr-public:TagResource", "ecr-public:UntagResource",
    "ecr-public:UploadLayerPart")

# The reply fields that carry encoded text. Never copied into a capture; a reply that holds one is refused before
# the copy. A field is added here when a capture is refused for `undecoded data`; it is never answered by decoding
# in place, by a mask, or by reading without the literals.
ENCODED_REPLY_FIELDS: Tuple[str, ...] = ("LogResult",)
# No argv may hold one of these: `lambda invoke --log-type Tail` is what puts LogResult into a reply.
FORBIDDEN_OPTIONS: Tuple[str, ...] = ("--log-type",)
# The only replies that are ever copied into a capture (redacted): each holds states and counts, no name.
COPIED_REPLIES: Tuple[Tuple[str, str], ...] = (("lambda", "invoke"), ("lambda", "invoke-payload"))

# What a read answers when the thing is not there. From memory of each service's API pages: the rehearsal records what the
# account really answers.
NOT_FOUND = frozenset((
    "ResourceNotFoundException", "ResourceNotFound", "NotFoundException", "NotFound", "404", "NoSuchBucket", "NoSuchEntity",
    "EntityNotFoundException", "NoSuchBucketPolicy", "NoSuchLifecycleConfiguration", "NoSuchPublicAccessBlockConfiguration",
    "ServerSideEncryptionConfigurationNotFoundError", "OwnershipControlsNotFoundError", "NoSuchTagSet", "NotConfiguredException",
    # ECR's (the image transport), from the API reference's error lists as remembered: no existing call answers with one of these
    "RepositoryNotFoundException", "RepositoryPolicyNotFoundException", "LifecyclePolicyNotFoundException", "RegistryPolicyNotFoundException",
    "ImageNotFoundException"))
# A code that means "not there" only with these words in the message (the code alone is the service's word for any
# bad request).
NOT_FOUND_WORDS = {("athena", "InvalidRequestException"): "is not found"}
# What a read answers when the caller is not allowed it: IAM's code, and the one Budgets' and Cost Explorer's models list
# (AccessDeniedException, the CLI's service models 2.35.1). Read so only by the two budget steps' reads (Aws.read_or_denied());
# every other read refuses it by its code as before
DENIED_CODES = frozenset(("AccessDenied", "AccessDeniedException"))
# A call that answers a missing thing with a code that also means "denied": the listing settles it. Not listed: not
# there. Listed: the call was denied, and that is a refusal. (From memory: a rule that does not exist is answered so;
# the delete is held to the same rule as the read, so that a create that failed can be torn down.)
AMBIGUOUS = {("iot", "get-topic-rule"): ("UnauthorizedException", "--rule-name", "rules"),
             ("iot", "delete-topic-rule"): ("UnauthorizedException", "--rule-name", "rules")}
# What in a reply says that the listing goes on: a token that is not empty, a flag that is true. The CLI follows the
# pages of most listings by itself; for three of the driver's it has no paginator (its own data, 2.35.1: Firehose's
# streams, Athena's workgroups, a thing's named shadows), and the driver follows none. A reply that says "more" is
# refused wherever it is read: half a listing is not judged.
MORE_TOKENS: Tuple[str, ...] = ("NextToken", "nextToken", "NextMarker", "nextMarker", "NextContinuationToken", "ContinuationToken",
                               "PaginationToken", "position")
MORE_FLAGS: Tuple[str, ...] = ("HasMoreDeliveryStreams", "IsTruncated")
ERROR_CODE = re.compile(r"An error occurred \(([A-Za-z0-9.]+)\) when calling the ([A-Za-z0-9]+) operation")
# WHAT THE CLI'S SKELETON CANNOT DO (seen on CLI 2.35.1, offline; the offline validation limits below apply).
# The commands that take an output file know no --generate-cli-skeleton at all ("Unknown options"): their arguments
# are read by nothing before the account does.
SKELETON_UNSUPPORTED: Tuple[Tuple[str, str], ...] = (("lambda", "invoke"), ("iot-data", "update-thing-shadow"),
                                                     ("iot-data", "delete-thing-shadow"), ("iot-data", "get-thing-shadow"),
                                                     ("s3api", "get-object"),
                                                     # push's login: a customization of the CLI, no operation of a service model, takes
                                                     # no skeleton either (from memory of the CLI's customizations; not seen offline)
                                                     ("ecr", "get-login-password"))
# And for many calls the CLI builds a sample reply that fails its OWN validation (a size of 0 where the model wants 1
# or more, a made-up id shorter than a real one) and exits 252 under the heading it would have for a bad value of ours.
# For such a call ONLY THE OPTIONS' NAMES, THE REQUIRED OPTIONS AND EACH SCALAR'S FORM WERE READ: the service model's
# validation of the call's own arguments never ran: a sample reply's failure does not validate a --tags map's
# values or the members of --environment.
# plan names these calls by service and operation (no value). The two are told apart line by line (sample_only()): a
# line is the call's own only when it names an option the call gave AND the value the call gave it, or says "in input",
# or says that a member is missing from or unknown in a document the call gave (by file or as a structure: the path's
# first member is an option of the call). The member is read by its WHOLE path: the sample reply of `athena
# get-work-group` has a member WorkGroup.Configuration.ExecutionRole whose made-up value has 13 characters, `WorkGroup`
# is also how the option --work-group reads, and a workgroup's name under a prefix of 8 characters has 13
# (`plan` could never be clean under such a prefix). A path that goes on into a member (`.Name`) cannot be
# about an option that was given plain words, which have no member. A text given by file has one more case (_made_up_text()):
# `ecr put-lifecycle-policy`'s sample reply holds the member's own name as its text, shorter than the model's least length.
SAMPLE_LINE = re.compile(r"^Invalid (value|length|type) for parameter ([A-Za-z0-9_]+)([^,]*), value: ([^,]*)")
SAMPLE_INDEX = re.compile(r"^(?:\[[0-9]+\])*")
# the first member of the path a Missing/Unknown line names: up to a `.`, a `[` or the `:`
SAMPLE_MEMBER = re.compile(r"^(?:Missing required|Unknown) parameter in ([A-Za-z0-9_]+)")
SAMPLE_HEAD = "Parameter validation failed:"


def _plain(value: str) -> bool:
    """Whether an option's value is plain words: no file, no JSON, no shorthand of a structure or a map."""
    return not value.startswith(("file://", "fileb://", "{", "[")) and "=" not in value


def _made_up_text(member: str, value: str, given: List[str]) -> bool:
    """Whether a length line is about the sample's made-up text and not about the one file the call gave for that option:
    the CLI makes up a text member as the member's own name, so its length is that of the name, and the file's text has
    another. A file that cannot be read, or whose text has that very length, stays the call's own."""
    if len(given) != 1 or not given[0].startswith("file://") or value != str(len(member)):
        return False
    try:
        text = Path(given[0][len("file://"):]).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return False
    return len(text) != len(member)


def sample_only(call: "Call", said: str) -> bool:
    """Whether what the CLI said after --generate-cli-skeleton output is ONLY its own sample reply failing its own
    validation. Anything it cannot place counts as the call's own: a refusal that is looked at costs a minute, a bad
    argument that is waved through is first seen in the account."""
    head, sep, rest = said.partition(SAMPLE_HEAD)
    lines = [ln.strip() for ln in rest.split("\n") if ln.strip()]
    if not sep or "usage:" in head or "arguments are required" in head or not lines:
        return False
    given: Dict[str, List[str]] = {}
    name = ""
    for arg in call.args:
        if arg.startswith("--"):
            name = "".join(w.capitalize() for w in arg[2:].split("-"))
            given[name] = given[name[:1].lower() + name[1:]] = []
        elif name:
            given[name].append(arg)
            given[name[:1].lower() + name[1:]] = given[name]
    for line in lines:
        m = SAMPLE_LINE.match(line)
        if m:
            kind, member, value = m.group(1), m.group(2), m.group(4).strip()
            if member not in given:
                continue
            values = given[member]
            if not values or any(v.startswith(("file://", "fileb://")) for v in values):
                if kind == "length" and not m.group(3).strip() and _made_up_text(member, value, values):
                    continue
                return False
            if SAMPLE_INDEX.sub("", m.group(3), count=1).strip():
                # the path goes on past the option's own name, and past any index of a list, into a member: the reply's when
                # every value the call gave is plain words; the call's own when it gave a structure in any form
                if all(_plain(v) for v in values):
                    continue
                return False
            if any((str(len(v)) if kind == "length" else v) == value for v in values):
                return False
        else:
            at = SAMPLE_MEMBER.match(line)
            if " in input:" in line or not at:
                return False
            # A member that is missing or unknown in a document the call gave (by file, or as a structure) is the CLI's
            # refusal of that document; so is it for an option given with no value. The sample reply's own member is told
            # by an option the call did not give, or gave as plain words, which have no member to lack.
            gave = given.get(at.group(1))
            if gave is not None and (not gave or not all(_plain(v) for v in gave)):
                return False
    return True


class TwinError(Exception):
    """A refusal, by name. Its text never holds a value of the names file or of a reply."""

    def __init__(self, name: str, detail: str, status: int = EXIT_REFUSED) -> None:
        super().__init__("%s: %s" % (name, detail))
        self.name = name
        self.detail = detail
        self.status = status


def refuse(name: str, detail: str) -> NoReturn:
    raise TwinError(name, detail)


# --------------------------------------------------------------------------------------------------- what is printed

def _usable_literal(value: str, masks: Set[str]) -> bool:
    return (len(value) >= REDACT.MIN_LITERAL and value == value.strip() and not any(ord(c) < 32 for c in value)
            and not any(value in mask for mask in masks))


class Out:
    """Everything this file prints. A text has the local directories replaced by their names, then goes through the
    redactor; what the redactor refuses is withheld, and its refusal (which holds no value) is printed instead."""

    def __init__(self) -> None:
        self.kinds: Dict[str, List[str]] = {}
        self.paths: List[Tuple[str, str]] = []
        self.literals: Any = REDACT.NONE
        self.stdout: Any = None
        self.stderr: Any = None
        home = os.path.expanduser("~")
        if home and home != "~":
            self.name(home, "<home>")
        self._build()

    def name(self, path: Any, mask: str) -> None:
        """A local directory is printed as `mask`, in every form a tool may write it."""
        p = os.path.abspath(str(path))
        forms = {p, p.replace("\\", "/")}
        try:
            real = os.path.realpath(p)
            forms |= {real, real.replace("\\", "/")}
        except OSError:
            pass
        for f in list(forms):
            if re.match(r"^[A-Za-z]:/", f):                      # Git Bash's form of a drive path
                forms.add("/" + f[0].lower() + f[2:])
                forms.add(f[0].lower() + f[1:])
                forms.add(f[0].upper() + f[1:])
        self.paths = sorted(set(self.paths) | {(f, mask) for f in forms if len(f) >= 3}, key=lambda t: (-len(t[0]), t[0]))

    def use(self, kinds: Dict[str, List[str]]) -> None:
        self.kinds = {k: list(v) for k, v in kinds.items()}
        self._build()

    def _build(self) -> None:
        kinds = {k: list(v) for k, v in self.kinds.items()}
        masks = set(REDACT.MASKS) | {"<%s>" % k for k in kinds} | {"<local>"}
        local = [v for v in (os.environ.get("USERNAME", ""), os.environ.get("USER", ""), os.environ.get("LOGNAME", ""))
                 if _usable_literal(v, masks)]
        if local:
            kinds["local"] = sorted(set(kinds.get("local", []) + local))
        self.literals = REDACT.Literals(kinds)

    def clean(self, text: str, as_json: bool = False) -> str:
        for form, mask in self.paths:
            text = text.replace(form, mask)
        try:
            return str(REDACT.redact_json(text, self.literals) if as_json else REDACT.redact_text(text, self.literals))
        except REDACT.RedactError as e:
            return "(withheld: %s)" % e

    def say(self, text: str = "", err: bool = False, as_json: bool = False) -> None:
        stream = (self.stderr or sys.stderr) if err else (self.stdout or sys.stdout)
        stream.write(self.clean(text, as_json).rstrip("\n") + "\n")
        stream.flush()


OUT = Out()


def say(text: str = "", err: bool = False, as_json: bool = False) -> None:
    OUT.say(text, err, as_json)


# --------------------------------------------------------------------------------------------------- local directories

def outside(value: Any, what: str) -> Path:
    """`value` as a directory outside every work tree, or a refusal that names no directory."""
    path = Path(os.path.abspath(os.path.expanduser(str(value))))
    why = REDACT.in_a_work_tree(path / "x")
    if why:
        refuse("inside-a-work-tree", "the %s would lie %s: it stays outside every work tree (nothing was read or written)" % (what, why))
    return path


RENAME_S = 1.0                                  # how long a rename is tried again while Windows refuses it: another process has the file open


def write_atomic(path: Path, data: bytes, durable: bool = False) -> None:
    """Written beside its place and renamed into it. `durable`: on the disk before the rename, so that a power cut leaves the old
    file or the new one, never an empty one; for what nothing can make again (a render can)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(str(tmp), "wb") as f:
        f.write(data)
        if durable:
            f.flush()
            os.fsync(f.fileno())
    end = time.monotonic() + RENAME_S
    while True:
        try:
            os.replace(str(tmp), str(path))
            return
        except PermissionError:                                     # a reader has it open for a moment (Windows alone refuses that)
            if time.monotonic() >= end:
                raise
            time.sleep(0.01)


REPLY_KEEP_S = 30 * 24 * 3600                   # replies/: how long a call's raw record and a config write's two files are kept
# What prune_replies() may take, by name: a run's raw record of a call that is no create (recover and a cleanup by hand read a
# made resource's id in a create's record), and the body and reply files of cockpit-desired and select (shadow_files()).
PRUNED_REPLIES = re.compile(r"[0-9]{8}T[0-9]{6}Z-[0-9]+-[0-9]{9}-[0-9]{4}-(?!.*-create-)[a-z0-9.-]+[.](?:json|err[.]txt)"
                            r"|(?:cockpit-desired|select)(?:-reply)?-[0-9a-f]{16}[.]json")


def prune_replies(replies: Path) -> None:
    """The files of PRUNED_REPLIES last written more than REPLY_KEEP_S ago go. Every other file stays, whatever its age."""
    oldest = time.time() - REPLY_KEEP_S
    for path in replies.iterdir():
        if PRUNED_REPLIES.fullmatch(path.name):
            with contextlib.suppress(OSError):          # another run took it, or has it open (Windows): the next run tries again
                if path.stat().st_mtime < oldest:
                    path.unlink()


def dump(obj: Any) -> str:
    return json.dumps(obj, indent=1, sort_keys=True, ensure_ascii=True) + "\n"


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


# --------------------------------------------------------------------------------------------------- the names file

PATH_KEYS = ("TWIN_THRESHOLDS", "TWIN_DERIVE", "TWIN_BREAKER_ZIP", "TWIN_CSR", "TWIN_CERTIFICATE_OUT", "TWIN_REHEARSAL_CSR",
             "TWIN_REHEARSAL_CERTIFICATE_OUT", "TWIN_ORIN_CSR", "TWIN_ORIN_CERTIFICATE_OUT") + tuple(
    key % k for k in FLEET_CARS for key in ("TWIN_FLEET_CSR_%d", "TWIN_FLEET_CERTIFICATE_OUT_%d"))
NAME_KEYS: Dict[str, Tuple[bool, str]] = {
    "TWIN_ACCOUNT": (True, r"[0-9]{12}"),
    "TWIN_REGION": (False, r"[a-z]{2}(?:-[a-z]+)+-[0-9]"),
    "TWIN_PROFILE": (True, r"[A-Za-z0-9_.-]{8,64}"),
    "TWIN_OPERATOR_ROLE": (True, r"[A-Za-z0-9_.-]{8,64}"),
    "TWIN_OPERATOR_MFA": (False, r"[01]"),
    "TWIN_PREFIX": (True, r"[a-z][a-z0-9]{7,23}"),
    "TWIN_THING": (True, r"[A-Za-z0-9_-]{8,128}"),
    "TWIN_BUCKET_SUFFIX": (True, r"[a-z0-9]{8,16}"),
    "TWIN_NOTICE": (True, r"[01]"),
    "TWIN_NOTICE_ADDRESS": (False, r"[^@\s,=]{1,64}@[A-Za-z0-9.-]{1,180}\.[A-Za-z]{2,24}"),
    "TWIN_IOT_LOG_GROUP_ADOPT": (False, r"[01]"),
    "TWIN_SHARES": (False, r"[0-9.]{1,12},[0-9.]{1,12},[0-9.]{1,12}"),
    "TWIN_N_DAYS": (False, r"[0-9]{1,3}(?:\.[0-9]{1,9})?"),
    "TWIN_FAILURE_ACTION_TYPE": (False, r"[A-Za-z0-9]{1,64}"),
    "TWIN_RULE_COUNT_METRIC": (False, r"[A-Za-z0-9.]{1,128}"),
    "TWIN_RULE_COUNT_DIMENSIONS": (False, r"[A-Za-z0-9]{1,64}=[A-Za-z0-9_.:-]{1,128}(?:,[A-Za-z0-9]{1,64}=[A-Za-z0-9_.:-]{1,128})*"),
    "TWIN_RULE_COUNT_READING": (False, r"per_execution|per_5kb_unit"),
    # The image transport: 1 adds the ECR steps; the pull role, given, adds the pull steps; the pull thing only if it is found that a
    # certificate with no thing gets no credentials
    "TWIN_ECR": (False, r"[01]"),
    "TWIN_PULL_ROLE": (False, r"[A-Za-z0-9_.-]{8,64}"),
    "TWIN_PULL_THING": (False, r"[A-Za-z0-9_-]{8,128}"),

    # the twin-only budget: 1 adds the steps operator-budget-policy and budget, and the command spend (the owner adds it by hand)
    "TWIN_BUDGET": (False, r"[01]"),
    # 1 renders the managed policy that lets the operator role write a stored object back without one car's rows (erase-car): the owner
    # makes it, attaches it and takes it off again, by hand
    "TWIN_ERASE": (False, r"[01]"),
    # the link-lost notice: 1 adds the steps link-lost-rule and link-lost-alarms; it needs the notice topic (TWIN_NOTICE=1)
    "TWIN_LINK_LOST": (False, r"[01]"),
    # the orders' shadow: 1 adds each car's wish-policy and wish-shadow
    "TWIN_WISH": (False, r"[01]"),
}
# car k's thing and MQTT client id, in TWIN_THING's form; its signing request and its PEM are PATH_KEYS
NAME_KEYS.update({"TWIN_FLEET_THING_%d" % k: (False, r"[A-Za-z0-9_-]{8,128}") for k in FLEET_CARS})
NAME_KEYS.update({k: (False, r"[^\x00-\x1f]{1,1024}") for k in PATH_KEYS})
# The six fleet keys. No call of a stop is made of any of them, and a stop is not refused by a fault in one (names_given(), stop)
FLEET_KEYS = tuple(key % k for k in FLEET_CARS for key in ("TWIN_FLEET_THING_%d", "TWIN_FLEET_CSR_%d", "TWIN_FLEET_CERTIFICATE_OUT_%d"))
CONTROL_KEYS = ("TWIN_STATE", "TWIN_RENDER", "TWIN_AWS", "TWIN_NO_NAMES_FILE")
ROW_19_KEYS = ("TWIN_RULE_COUNT_METRIC", "TWIN_RULE_COUNT_DIMENSIONS", "TWIN_RULE_COUNT_READING")
NAMES_FILE = "names.env"
# The names every resource's own name is made of, the role and the profile every call is sent under, and the switch
# that decides whether the table has the notice's steps. A state records them with its first write, as salted
# fingerprints, and no command runs under other values than the ones its records were made under (hold_names()).
# The role and the profile are in no call's own arguments and so in no printed render: without them here an approval
# printed under one role was one `literals` away from running under another. Row 19's
# three keys are NOT bound, since they are given while the twin stands: table() keeps their steps while the state
# records the alarm as made.
BOUND_NAMES = ("TWIN_ACCOUNT", "TWIN_REGION", "TWIN_PREFIX", "TWIN_THING", "TWIN_BUCKET_SUFFIX", "TWIN_OPERATOR_ROLE", "TWIN_PROFILE",
               "TWIN_NOTICE")
# The four of them that do not hold the one-command stop (hold_names()): `trip` is held to the account only. No
# call of a stop, its invoke or its four calls by hand, is made of any of the four.
STOP_NOT_HELD = ("TWIN_OPERATOR_ROLE", "TWIN_PROFILE", "TWIN_BUCKET_SUFFIX", "TWIN_NOTICE")
# The four of them that the manual stop's four calls by hand are made of. The certificate's id is a fact of the state: it is
# this twin's only when the state was made under these four as the names file gives them now (stop_certificate()).
STOP_NAMES = ("TWIN_ACCOUNT", "TWIN_REGION", "TWIN_PREFIX", "TWIN_THING")
# The one required key the stop needs no value of: its invoke is made of the prefix, its identity check is the account
# alone, and the four calls by hand carry no role. A names file that lost the key, or gives it in a form the driver does
# not take (a role renamed or deleted, and the line edited after it), does not cost the one-command stop: the lack is said
# and the trip goes on (names_given(), stop). The profile is NOT such a key: every call is sent under it.
STOP_NEEDS_NOT = ("TWIN_OPERATOR_ROLE",)
# BOUND ONCE RECORDED (the image transport). Not among BOUND_NAMES, which every state binds with its first write: a state made
# without the image transport records no fingerprint of them, and would be refused (names-changed) for a key it never stood on. Each key with
# the steps whose record binds it: a state records the key's fingerprint when one of its steps is recorded (Twin.bind_late()), and
# while one of its steps is ON RECORD in any form but `absent` and `deleted` (an owner's `verified`, an action's `done`, a record
# taken back as `stale` among them) every command but `trip` is refused under another value, or none. The pull role by every pull
# step: twinctl never deletes the owner's pull role, so once `apply pull-role` has read it the binding stays for good, as
# TWIN_OPERATOR_ROLE's does, and the way out is the twin's own (`literals` and `baseline --again` once nothing stands). The pull
# thing by its own step: pull-attachment's detach and the certificate's teardown read it by that name, and under another
# one they would record "deleted" while the old thing kept the certificate. Nothing of a stop is made of either.
LATE_BOUND: Dict[str, Tuple[str, ...]] = {"TWIN_PULL_ROLE": PULL_STEPS, "TWIN_PULL_THING": ("pull-thing",)}
# car k's thing is bound once recorded as LATE_BOUND's keys are, by EVERY step of car k, from the first
# one recorded (fleet-policy-k's render is made of the thing's name and may be applied before fleet-thing-k), and held while any of
# them is on record. A table of its own beside the image transport's, which a test holds as it is; ALL_LATE_BOUND is what the binding reads
FLEET_BOUND: Dict[str, Tuple[str, ...]] = {"TWIN_FLEET_THING_%d" % k: fleet_steps(k) for k in FLEET_CARS}
ALL_LATE_BOUND: Dict[str, Tuple[str, ...]] = dict(LATE_BOUND, **FLEET_BOUND)
# The twin-only budget: TWIN_BUDGET is bound once one of its two steps is recorded, as LATE_BOUND's keys are, and never with a
# state's first write: a state made before the key existed stays valid. A table of its own beside the two above, which tests hold
# as they are; LATE_KEYS is what the binding reads, and what the stop is not held to
BUDGET_BOUND: Dict[str, Tuple[str, ...]] = {"TWIN_BUDGET": E3_STEPS}
# The orders' shadow: TWIN_WISH is bound once a wish step of any car is recorded, by the same rule
WISH_BOUND: Dict[str, Tuple[str, ...]] = {"TWIN_WISH": WISH_STEPS}
LATE_KEYS: Dict[str, Tuple[str, ...]] = dict(ALL_LATE_BOUND, **BUDGET_BOUND, **WISH_BOUND)
WINDOWS = sys.platform == "win32"


def names_given(state_dir: Path, lenient: bool = False, stop: bool = False) -> Tuple[Dict[str, str], Dict[str, str]]:
    """What the names file and the environment give: (the values, each in its key's form; for the keys whose value is NOT
    taken, why, as a clause that goes after the key's name and holds no value). Not lenient, every fault is a refusal by
    its name and the second is empty: that is read_names(), the reading every command stands on. WITH `stop`, THE ONE-COMMAND
    STOP'S OWN READING, one fault is no refusal: a key of STOP_NEEDS_NOT that is not set, or has not its form, is left out
    and named in the second, and so is a fleet key (FLEET_KEYS) whose value has not its form; every other fault is refused
    as for every command.

    LENIENT IS THE STOP'S OWN READING, for the file of the four calls by hand (hand_text()), and nothing else reads so.
    Nothing is refused: a names file that cannot be read gives nothing, a line or a variable that is no KEY=VALUE of a
    known key is passed over, and a value that has not its key's form, or is the one region the twin is not written
    for, is left out and its key named. A stop under a names file with one fault still gets every value that is in
    order. ONE VALUE IS NOT ASSUMED: the region has a default, and "a misspelt key must not read as unset" holds here
    too, so once anything was passed over unread a region that was not given is named as not taken, and its default
    is not put in its place."""
    values: Dict[str, str] = {}
    unfit: Dict[str, str] = {}
    holes = False                                                   # lenient: something of the names was passed over unread

    def bad(name: str, detail: str) -> None:
        if not lenient:
            refuse(name, detail)

    path = state_dir / NAMES_FILE
    if os.environ.get("TWIN_NO_NAMES_FILE", "") not in ("", "0"):
        pass
    elif path.is_file():
        try:
            text = path.read_text(encoding="utf-8-sig")             # a byte order mark an editor left is no part of the first key
        except (OSError, UnicodeDecodeError):
            bad("names-unreadable", "the state directory's %s cannot be read as UTF-8" % NAMES_FILE)
            text, holes = "", True
        for n, line in enumerate(text.split("\n"), 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            key, eq, value = line.partition("=")
            key = key.strip()
            if not eq or key not in NAME_KEYS:
                bad("names-key-unknown", "line %d of the state directory's %s is no KEY=VALUE of a key twinctl knows (a misspelt key "
                    "must not read as unset)" % (n, NAMES_FILE))
                holes = True
                continue
            values[key] = value.strip()
            if WINDOWS and key in PATH_KEYS and re.match(r"^/[A-Za-z]/", values[key]):
                # Git Bash turns /e/... into E:/... on a command line and in the environment; nothing does in a file's text,
                # and Windows Python then looks for \e\... on the current drive (input-missing)
                if stop and key in FLEET_KEYS:
                    unfit[key] = "is given in Git Bash's form (/x/...), which Windows Python reads as no path"
                    continue
                bad("names-path-form", "line %d of the state directory's %s gives %s in Git Bash's form (/x/...): the file is read by "
                    "Windows Python, which gets no path conversion. Write it as X:/..." % (n, NAMES_FILE, key))
    for key, value in os.environ.items():
        if not key.startswith("TWIN_") or key in CONTROL_KEYS:
            continue
        if key not in NAME_KEYS:
            bad("names-key-unknown", "the environment holds a TWIN_ variable twinctl does not know (variable %d of the TWIN_ ones, "
                "by name order): a misspelt key must not read as unset"
                % (sorted(k for k in os.environ if k.startswith("TWIN_")).index(key) + 1))
            holes = True
            continue
        values[key] = value.strip()
    for key, (required, pattern) in sorted(NAME_KEYS.items()):
        if stop and key in STOP_NEEDS_NOT and (values.get(key, "") == "" or not re.fullmatch(pattern, values[key])):
            # the stop needs no value of this key: its fault is said by the key (Twin puts it into `lacks`), and not refused
            unfit[key] = "is not set" if values.get(key, "") == "" else "is not given in the form twinctl takes for it"
            continue
        if stop and key in FLEET_KEYS and values.get(key, "") != "" and not re.fullmatch(pattern, values[key]):
            # nor a fleet key's value that has not its form, as a fault between the fleet keys does not (Names)
            unfit[key] = "is not given in the form twinctl takes for it"
            continue
        if key not in values or values[key] == "":
            values.pop(key, None)
            if required:
                bad("names-missing", "%s is not set, in the state directory's %s or the environment" % (key, NAMES_FILE))
            continue
        if not re.fullmatch(pattern, values[key]):
            bad("names-invalid", "%s does not have the form twinctl takes for it (sdv/cloud/.env.example says which); the value is "
                "not printed" % key)
            unfit[key] = "is not given in the form twinctl takes for it"
        elif key == "TWIN_REGION" and values[key] == GLOBAL_REGION:
            # HERE, where the names are held to their form, so that `literals`, `plan` and every other command refuse alike
            # and before anything is rendered. By the key, never by the value (which a refusal of this file never holds).
            bad("names-region-not-taken", "TWIN_REGION names the one region the twin is not written for (the value is not printed): the "
                "bucket's create passes a LocationConstraint, which the service refuses for that region, and the exit's check of the "
                "account's Block Public Access reads a second time through it, a read written for a twin that lives in another "
                "one. Give another region (sdv/cloud/.env.example)")
            unfit[key] = "names the one region the twin is not written for"
    for key in unfit:
        values.pop(key, None)
    if holes and "TWIN_REGION" not in values and "TWIN_REGION" not in unfit:
        unfit["TWIN_REGION"] = ("is not given, and its default is not put in its place: something of the names was passed over unread, "
                                "and a misspelt key must not read as unset")
    return values, unfit


def read_names(state_dir: Path) -> Dict[str, str]:
    """The names file's values with the environment's on top. A key that is not known is refused, in either."""
    return names_given(state_dir)[0]


def stop_names(prefix: str, thing: str, rehearsal: bool) -> Tuple[str, str, str]:
    """The three names the manual stop's four calls by hand are made of: (the rule, the device policy, the thing, which is the
    client's id), from the prefix and the thing's name. One place: Names takes them from here, and so does the file a
    stop writes before it has any Names (hand_text())."""
    p = prefix + ("rh" if rehearsal else "")
    return p + "_telemetry", p + "-device", (p + "-thing") if rehearsal else thing


def arn_of(service: str, region: str, account: str, resource: str) -> str:
    return "arn:aws:%s:%s:%s:%s" % (service, region, account, resource)


class Names:
    """Every name the twin's resources carry, derived from the names file. With `rehearsal`, the rehearsal's set: the same
    kinds under the prefix and two more letters, in a state of their own."""

    def __init__(self, values: Dict[str, str], rehearsal: bool = False, stop: bool = False) -> None:
        self.v = values
        self.rehearsal = rehearsal
        self.account = values["TWIN_ACCOUNT"]
        self.region = values.get("TWIN_REGION", REGION_DEFAULT)
        self.profile = values["TWIN_PROFILE"]
        self.operator_role = values.get("TWIN_OPERATOR_ROLE", "")           # "" only in a stop whose names file gives no usable one
        self.mfa = values.get("TWIN_OPERATOR_MFA", "1") == "1"
        self.prefix = values["TWIN_PREFIX"]
        self.notice = values["TWIN_NOTICE"] == "1"
        if not values["TWIN_THING"].startswith(self.prefix):
            refuse("names-invalid", "TWIN_THING does not begin with TWIN_PREFIX: the operator role's resources are the prefix's")
        p = self.prefix + ("rh" if rehearsal else "")
        self.p = p
        self.tag_key = TAG_KEY
        self.rule, self.policy, self.thing = stop_names(self.prefix, values["TWIN_THING"], rehearsal)
        self.bucket = "%s-telemetry-%s" % (p, values["TWIN_BUCKET_SUFFIX"])
        self.firehose_log_group = p + "-firehose-errors"
        self.firehose_log_stream = "delivery"
        self.stream = p + "-telemetry"
        self.glue_database = p + "_twin"
        self.glue_table = "telemetry"
        self.workgroup = p + "-twin"
        self.function = p + "-breaker"
        self.breaker_log_group = "/aws/lambda/" + self.function
        self.iot_log_group = IOT_LOG_GROUP
        self.topic = p + "-notice"
        self.rule_role = p + "-rule-role"
        self.firehose_role = p + "-firehose-role"
        self.iot_logging_role = p + "-iot-logging-role"
        self.breaker_role = p + "-breaker-role"
        self.alarm = {k: "%s-%s" % (p, k) for k in BREAKER_ALARMS + ("errors", "rule-count") + LINK_LOST_ALARMS}
        self.alarm.update({k: "%s-%s" % (p, k) for k in MATH_ALARMS})
        self.link_lost_rule = p + "_link_lost"
        self.link_lost = values.get("TWIN_LINK_LOST", "0") == "1"          # the key's; a Twin whose state records one of its steps sets it
        if self.link_lost and not self.notice and not stop:
            refuse("names-invalid", "TWIN_LINK_LOST=1 needs TWIN_NOTICE=1: the link-lost notice goes to the notice topic and has no "
                   "other target")
        # The image transport's names. The repositories and the role alias are fixed design values; the pull policy is
        # the prefix's like every IoT policy of the twin (the operator role's Policies statement); the pull role is the owner's. `ecr`
        # is the key's here; a Twin whose state records an ECR step as standing sets it whatever the key says (Twin.__init__)
        self.ecr = values.get("TWIN_ECR", "0") == "1"
        self.pull_role = values.get("TWIN_PULL_ROLE", "")
        self.pulls = bool(self.pull_role) and not rehearsal         # the pull steps are in the table; a Twin whose state records one sets it
        self.pull_thing = values.get("TWIN_PULL_THING", "")
        if self.pull_thing and not self.pull_thing.startswith(self.prefix):
            refuse("names-invalid", "TWIN_PULL_THING does not begin with TWIN_PREFIX: the operator role's things are the prefix's")
        self.pull_policy = self.prefix + "-ecr-pull"
        self.update_code = False                    # the code update's grant in the operator policy: Twin sets it (update_grant())
        self.repositories = ["%s/%s" % (ECR_NAMESPACE, app) for app in ECR_APPS]
        self.ota_repositories = ["%s/%s" % (ECR_NAMESPACE, name) for name in ECR_OTA]   # the release repositories, in steps of their own
        # The key's, as `ecr` is; a Twin whose state records an OTA step as standing sets it. Not set by the app's ECR
        # steps standing, so that TWIN_ECR=0 with only those keeps every output as it is without these steps
        self.ota = self.ecr
        self.registry = "%s.dkr.ecr.%s.amazonaws.com" % (self.account, self.region)
        self._thresholds: Optional[Dict[str, int]] = None
        try:
            self.topics = TOPICS.Topics(self.thing, self.rule)
        except ValueError:
            refuse("names-invalid", "the thing's or the rule's name cannot go into a topic (sdv/connector/topics.py); the value is not "
                   "printed")
        # THE FLEET: car k's thing, by its key TWIN_FLEET_THING_k. A fault is refused by the key, never by
        # the value; in a stop it is said (`fleet_unfit`) and the fleet's things are left out: the stop is held to the account only
        self.update_config = False                  # the configuration update's grant in the operator policy: Twin sets it (config_grant())
        self.fleet: Dict[int, str] = {k: values["TWIN_FLEET_THING_%d" % k] for k in FLEET_CARS if values.get("TWIN_FLEET_THING_%d" % k)}
        self.fleet_unfit = self._fleet_fault()
        if self.fleet_unfit:
            if not stop:
                refuse("names-invalid", self.fleet_unfit + " (the value is not printed)")
            self.fleet = {}
        # The twin-only budget: the switch (a Twin whose state records one of its two steps sets it whatever the key says, as
        # TWIN_ECR's), the budget's name of the prefix and the managed policy's of the operator role, each masked wherever it is printed
        self.budget = values.get("TWIN_BUDGET", "0") == "1"
        self.wish = values.get("TWIN_WISH", "0") == "1"             # the orders' shadow; a Twin whose state records a wish step sets it
        self.budget_name = self.prefix + "-twin"
        self.budget_policy = self.operator_role + "-budget-read"
        self.erase = values.get("TWIN_ERASE", "0") == "1"
        self.erase_policy = self.operator_role + "-erase"

    def _fleet_fault(self) -> str:
        """Why the fleet's things cannot be taken, as a sentence that names keys and no value, or ""."""
        others = [("TWIN_THING", self.v["TWIN_THING"]), ("TWIN_PULL_THING", self.v.get("TWIN_PULL_THING", "")),
                  ("the rehearsal's thing", stop_names(self.prefix, "", True)[2])]
        for k in FLEET_CARS:
            key = "TWIN_FLEET_THING_%d" % k
            thing = self.fleet.get(k)
            if thing is None:
                continue
            before = [j for j in FLEET_CARS if j < k and j not in self.fleet]
            if before:
                return "%s is given without TWIN_FLEET_THING_%d: the cars are numbered in order, car B (2) before car C (3)" % (key, before[0])
            if not thing.startswith(self.prefix):
                return "%s does not begin with TWIN_PREFIX: the operator role's things are the prefix's" % key
            for what, other in others + [("TWIN_FLEET_THING_%d" % j, self.fleet[j]) for j in FLEET_CARS if j < k and j in self.fleet]:
                if thing == other:
                    return "%s is the same name as %s: each car has a thing of its own" % (key, what)
            try:
                TOPICS.Topics(thing, self.rule)
            except ValueError:
                return "%s cannot go into a topic (sdv/connector/topics.py)" % key
        return ""

    def fleet_policy(self, k: int) -> str:
        return self.prefix + "-device-%d" % k

    def wish_policy(self, car: int = 0) -> str:
        return (self.fleet_policy(car) if car else self.prefix + "-device") + "-wish"

    def fleet_thing(self, k: int) -> str:
        """Car k's thing, or a refusal by its key when the names file does not give it (a car the state keeps in the table)."""
        if k not in self.fleet:
            refuse("names-missing", "TWIN_FLEET_THING_%d is not given in the form twinctl takes for it, and the state records a step of "
                   "car %d: its renders wait for the key" % (k, k))
        return self.fleet[k]

    def thresholds(self) -> Dict[str, int]:
        """The thresholds file's counts, read and checked once (load_thresholds)."""
        if self._thresholds is None:
            self._thresholds = load_thresholds(self)
        return self._thresholds

    def thresholds_sha256(self) -> str:
        """The sha256 of the thresholds file's bytes as they stand, for a file that load_thresholds takes (refused by
        the same names otherwise). It is what the burst tool is given as --thresholds-sha256: a hash, and no count."""
        self.thresholds()
        try:
            return hashlib.sha256(Path(os.path.expanduser(self.v["TWIN_THRESHOLDS"])).read_bytes()).hexdigest()
        except OSError:
            refuse("thresholds-missing", "the thresholds file could not be read again for its sha256")

    # --- ARNs: known from the names before anything exists
    def arn(self, service: str, resource: str, region: Optional[str] = None) -> str:
        return arn_of(service, self.region if region is None else region, self.account, resource)

    def role_arn(self, name: str) -> str:
        return "arn:aws:iam::%s:role/%s" % (self.account, name)

    def role_policy_name(self, name: str) -> str:
        return name + "-policy"

    @property
    def bucket_arn(self) -> str:
        return "arn:aws:s3:::" + self.bucket

    @property
    def function_arn(self) -> str:
        return self.arn("lambda", "function:" + self.function)

    @property
    def topic_arn(self) -> str:
        return self.arn("sns", self.topic)

    def rule_sources(self) -> Any:
        """Whom the rule role's trust admits: the topic rules that write with it, each by its ARN. One rule is a string, as it was."""
        rule = self.arn("iot", "rule/" + self.rule)
        return [rule, self.arn("iot", "rule/" + self.link_lost_rule)] if self.link_lost else rule

    def alarm_arn(self, key: str) -> str:
        return self.arn("cloudwatch", "alarm:" + self.alarm[key])

    def log_group_arn(self, name: str) -> str:
        return self.arn("logs", "log-group:" + name)

    @property
    def budget_arn(self) -> str:
        """A budget's ARN has no region (the Service Authorization Reference's form as remembered: not read here)."""
        return "arn:aws:budgets::%s:budget/%s" % (self.account, self.budget_name)

    @property
    def budget_policy_arn(self) -> str:
        return "arn:aws:iam::%s:policy/%s" % (self.account, self.budget_policy)

    @property
    def erase_policy_arn(self) -> str:
        return "arn:aws:iam::%s:policy/%s" % (self.account, self.erase_policy)

    def path(self, key: str, what: str) -> Path:
        """A file the names file points at; refused by name when the key is unset or the file is not there."""
        if key not in self.v:
            refuse("input-unset", "%s is not set: %s" % (key, what))
        path = Path(os.path.expanduser(self.v[key]))
        if not path.is_file():
            refuse("input-missing", "the file %s names is not there: %s" % (key, what))
        return path

    def context(self) -> Dict[str, Any]:
        """The placeholders every template may use, less the ones a render looks up as it needs them (lookup())."""
        c: Dict[str, Any] = {
            "ACCOUNT": self.account, "REGION": self.region, "PREFIX": self.prefix, "TAG_KEY": self.tag_key,
            "BUCKET": self.bucket, "BUCKET_ARN": self.bucket_arn,
            "FIREHOSE_LOG_GROUP": self.firehose_log_group, "FIREHOSE_LOG_STREAM": self.firehose_log_stream,
            "FIREHOSE_LOG_GROUP_ARN": self.log_group_arn(self.firehose_log_group),
            "STREAM": self.stream, "STREAM_ARN": self.arn("firehose", "deliverystream/" + self.stream),
            "RULE": self.rule, "RULE_ARN": self.arn("iot", "rule/" + self.rule),
            "THING": self.thing, "CLIENT_ARN": self.arn("iot", "client/" + self.thing),
            "POLICY": self.policy, "POLICY_ARN": self.arn("iot", "policy/" + self.policy),
            "GLUE_DATABASE": self.glue_database, "GLUE_TABLE": self.glue_table,
            "FUNCTION": self.function, "FUNCTION_ARN": self.function_arn,
            "BREAKER_LOG_GROUP_ARN": self.log_group_arn(self.breaker_log_group),
            "IOT_LOG_GROUP": self.iot_log_group, "IOT_LOG_GROUP_ARN": self.log_group_arn(self.iot_log_group),
            "TOPIC_ARN": self.topic_arn,
            "RULE_ROLE_ARN": self.role_arn(self.rule_role), "FIREHOSE_ROLE_ARN": self.role_arn(self.firehose_role),
            "IOT_LOGGING_ROLE_ARN": self.role_arn(self.iot_logging_role), "BREAKER_ROLE_ARN": self.role_arn(self.breaker_role),
            "OPERATOR_ROLE_ARN": self.role_arn(self.operator_role),
            "FAILURE_ACTION_TYPE": self.v.get("TWIN_FAILURE_ACTION_TYPE", "Firehose"),
            "BREAKER_ACTIONS": [self.function_arn] + ([self.topic_arn] if self.notice else []),
            "NOTICE_ACTIONS": [self.topic_arn],
            # only the image transport's templates use these
            "ECR_REPOSITORIES_ARN": self.arn("ecr", "repository/%s/*" % ECR_NAMESPACE), "ROLE_ALIAS_ARN": self.arn("iot", "rolealias/" + ROLE_ALIAS),
            "PULL_ROLE_ARN": self.role_arn(self.pull_role), "LIFECYCLE_KEEP": LIFECYCLE_KEEP,
            # only the budget's three templates use these (the notice address is looked up, and refused by its key when it is not given)
            "BUDGET_NAME": self.budget_name, "BUDGET_ARN": self.budget_arn, "BUDGET_POLICY_ARN": self.budget_policy_arn,
            "CAP_USD": "%.1f" % DECIDED_CAP_USD, "COST_TAG_FILTER": "%s$%s" % (COST_TAG, self.prefix),
        }
        c["LINK_LOST_RULE"] = self.link_lost_rule
        c["RULE_SOURCES"] = self.rule_sources()
        for key in BREAKER_ALARMS + ("errors", "rule-count") + LINK_LOST_ALARMS:
            up = key.upper().replace("-", "_")
            c["ALARM_" + up] = self.alarm[key]
            c["ALARM_%s_ARN" % up] = self.alarm_arn(key)
            c["SID_" + up] = "alarm-" + key
        for key in MATH_ALARMS:
            up = key.upper().replace("-", "_")
            c.update({"ALARM_" + up: self.alarm[key], "ALARM_%s_ARN" % up: self.alarm_arn(key), "SID_" + up: "alarm-" + key})
        return c


# --------------------------------------------------------------------------------------------------- the thresholds

THRESHOLD_KEYS = {"bytes": "Firehose.IncomingBytes", "records": "Firehose.IncomingRecords", "shadow": "IoT.UpdateThingShadow.Accepted",
                  "publish": "IoT.PublishIn.Success", "failure": "IoT.RuleAction.Failure", "errors": "Lambda.Errors"}
RULE_COUNT_KEYS = {"per_execution": "IoT.RulesExecuted.per_execution", "per_5kb_unit": "IoT.RulesExecuted.per_5kb_unit"}
DECIDED_CAP_USD = 10.0                          # the cap, a design value
MODEL_MONTH_DAYS = 730.0 / 24.0                 # the model's month: the N a file is held to unless TWIN_N_DAYS names the owner's
DECIDED_THINGS = 1
DECIDED_CONFIG_CHANGE_S = 60


def priced_alarms(n: Names) -> int:
    """How many alarm metrics the thresholds file has to have priced (the service bills an alarm by its metrics): the six of the breaker,
    the notice alarm, the link-lost notice's two, and each metric of the cost alarms' sums (the pulls' only with the pull steps)."""
    summed = COST_ALARMS + (PULL_ALARMS if n.pulls else ())
    return (6 + (1 if n.notice else 0) + (len(LINK_LOST_ALARMS) if n.link_lost else 0)
            + (0 if n.rehearsal else sum(len(MATH_SIGNS[key]) for key in summed)))


def load_thresholds(n: Names) -> Dict[str, int]:
    """The thresholds of the file the names file points at: {alarm key: count}. Refused by name when the file is not
    there, when derive.py's own check does not pass it, or when a design field is not the decided value."""
    if "TWIN_THRESHOLDS" not in n.v:
        refuse("thresholds-unset", "TWIN_THRESHOLDS is not set: the alarms are rendered from the thresholds file derive.py wrote")
    path = Path(os.path.expanduser(n.v["TWIN_THRESHOLDS"]))
    if REDACT.in_a_work_tree(path):
        refuse("thresholds-inside-a-work-tree", "the thresholds file stays outside every work tree")
    if not path.is_file():
        refuse("thresholds-missing", "the thresholds file is not there: the owner has not chosen the breaker's numbers, or derive.py "
               "refused them (the stop names rule)")
    derive = Path(os.path.expanduser(n.v["TWIN_DERIVE"])) if "TWIN_DERIVE" in n.v else path.parent / "derive.py"
    if not derive.is_file():
        refuse("thresholds-check-unavailable", "derive.py is not beside the thresholds file (or where TWIN_DERIVE says): its own check "
               "cannot be run, so no alarm is rendered")
    try:
        done = subprocess.run([sys.executable, "-B", str(derive), "--check", str(path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              stdin=subprocess.DEVNULL, timeout=600)
    except (OSError, subprocess.TimeoutExpired):
        refuse("thresholds-check-unavailable", "derive.py could not be run")
    if done.returncode != 0:
        names = sorted(set(re.findall(r"refused: ([A-Za-z0-9_.:-]+):", done.stderr.decode("utf-8", "replace"))))
        refuse("thresholds-check-failed", "derive.py --check does not pass the thresholds file (exit %d; its refusals: %s)"
               % (done.returncode, ", ".join(names) or "none named"))
    try:
        doc = json.loads(path.read_text(encoding="ascii"))
        d, t = doc["design"], doc["thresholds"]
        if not isinstance(d, dict) or not isinstance(t, dict):
            raise TypeError
    except (OSError, ValueError, KeyError, TypeError):
        refuse("thresholds-unreadable", "the thresholds file is no thresholds document")

    def number(x: Any) -> bool:
        return isinstance(x, (int, float)) and not isinstance(x, bool)

    if "TWIN_SHARES" not in n.v:
        refuse("thresholds-design:shares", "TWIN_SHARES is not set: the file's shares are held to the ones the owner chose")
    try:
        shares = [float(s) for s in n.v["TWIN_SHARES"].split(",")]
    except ValueError:
        refuse("names-invalid", "TWIN_SHARES is not three numbers")
    try:
        decided_n = float(n.v["TWIN_N_DAYS"]) if "TWIN_N_DAYS" in n.v else MODEL_MONTH_DAYS
    except ValueError:
        refuse("names-invalid", "TWIN_N_DAYS is no number")
    held: List[Tuple[str, bool]] = [
        ("cap_usd", number(d.get("cap_usd")) and d.get("cap_usd") == DECIDED_CAP_USD and d.get("decided_cap_usd") == DECIDED_CAP_USD),
        ("n_days", number(d.get("n_days")) and abs(d["n_days"] - decided_n) <= 1e-9),
        ("things", d.get("things") == DECIDED_THINGS and not isinstance(d.get("things"), bool)),
        ("alarms_priced", d.get("alarms_priced") == priced_alarms(n) and not isinstance(d.get("alarms_priced"), bool)),
        ("config_change_s", d.get("config_change_s") == DECIDED_CONFIG_CHANGE_S and not isinstance(d.get("config_change_s"), bool)),
        ("batch_bytes", number(d.get("batch_bytes")) and d.get("batch_bytes") == d.get("batch_bytes_largest")),
        ("shares", all(number(d.get(k)) and abs(d[k] - s) <= 1e-12
                       for k, s in zip(("share_messages", "share_bytes", "share_shadow"), shares))),
    ]
    for field, ok in held:
        if not ok:
            refuse("thresholds-design:" + field, "the thresholds file's design field %s is not the decided value (every alarm metric of the "
                   "table is priced: the notice topic, TWIN_LINK_LOST and the pull steps decide their count, here %d; TWIN_SHARES holds the "
                   "owner's shares, and TWIN_N_DAYS the owner's N when it is not the model's month)" % (field, priced_alarms(n)))
    out: Dict[str, int] = {}
    keys = dict(THRESHOLD_KEYS)
    if not n.notice:
        keys.pop("errors")
    if "TWIN_RULE_COUNT_READING" in n.v:
        keys["rule-count"] = RULE_COUNT_KEYS[n.v["TWIN_RULE_COUNT_READING"]]
    for key, name in sorted(keys.items()):
        value = t.get(name)
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            refuse("thresholds-value:" + name, "the thresholds file holds no whole count of 1 or more for %s" % name)
        out[key] = value
    for key in ("failure", "errors"):
        if out.get(key, 1) != 1:
            refuse("thresholds-value:" + THRESHOLD_KEYS[key], "the threshold of %s is not 1" % THRESHOLD_KEYS[key])
    return out


# --------------------------------------------------------------------------------------------------- the state

def salt(top: Path) -> bytes:
    """The state directory's own random value: it salts the renders' hashes and the names' fingerprints, and never
    leaves the directory."""
    path = top / "salt"
    if not path.is_file():
        write_atomic(path, os.urandom(32), durable=True)
    return path.read_bytes()


def fingerprint(s: bytes, key: str, value: str) -> str:
    """What a state records in place of one of the names it was made under: the key and the value, salted and hashed."""
    return hashlib.sha256(s + key.encode("ascii") + b"\0" + value.encode("utf-8")).hexdigest()[:32]


STATE_LOCK_S = 5.0                              # how long a write of the state waits for another run's write; then it goes on without the lock


@contextlib.contextmanager
def state_lock(path: Path) -> Iterator[None]:
    """One run at a time between the read and the rename of one write of `path`. The operating system's lock, which a run that is
    killed lets go of. Held for that write alone, waited for STATE_LOCK_S, and never a refusal: a stop is not held up by it."""
    try:
        f = open(str(path.with_name(path.name + ".lock")), "ab")
    except OSError:
        yield
        return
    with f:
        end = time.monotonic() + STATE_LOCK_S
        while True:
            try:
                if sys.platform == "win32":
                    import msvcrt
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= end:
                    break
                time.sleep(0.02)
        yield                                                       # closing the file lets the lock go


def _merge(ours: Any, base: Any, theirs: Any) -> None:
    """Put into `ours`, in place, what another run changed since `base`: an entry this run did not change is taken as `theirs` has it,
    one this run changed stays. `ours` and `theirs` are two dicts, or two lists that only ever grow. An entry keeps its object, so
    a caller that holds a record goes on writing into the state."""
    if isinstance(ours, list):
        tail = ours[len(base):]
        ours[len(base):] = theirs[len(base):] + tail
        for i, was in enumerate(base[:len(theirs)]):
            if ours[i] == was:
                ours[i] = theirs[i]
        return
    for key in [k for k in theirs if theirs[k] != base.get(k) and ours.get(k) == base.get(k)]:
        if isinstance(ours.get(key), dict) and isinstance(theirs[key], dict):
            ours[key].clear()
            ours[key].update(theirs[key])
        else:
            ours[key] = theirs[key]
    for key in [k for k in ours if k in base and k not in theirs and ours[k] == base[k]]:
        del ours[key]


class State:
    """<state>/state.json: what each step did, the facts a reply gave, and (as salted fingerprints, `names`) the names it
    was made under. Written whole, by write-then-rename, after every call that changed anything: a run that stops
    half-way leaves what `teardown` finishes from. ANOTHER RUN MAY WRITE IT MEANWHILE (a `trip` beside a long `push`): every
    write reads the file again first and changes only the entries this run changed. The version before the last write is
    kept beside it (state.json.bak), for the owner: nothing here reads it. `blank` is a state that could not be read, for the stop alone: it
    knows nothing, and it is never written over what is there."""

    def __init__(self, directory: Path, blank: bool = False) -> None:
        self.dir = directory
        self.path = directory / "state.json"
        self.frozen = blank
        self.bound: Optional[Dict[str, str]] = None                 # the present names' fingerprints: recorded with the first write
        self.data: Dict[str, Any] = {"v": 1, "steps": {}, "facts": {}}
        self.base: Dict[str, Any] = {}                              # what the file held when this run last read or wrote it
        if self.path.is_file() and not blank:
            try:
                self.data = self.parse(self.path.read_bytes())
                self.base = copy.deepcopy(self.data)
            except (OSError, ValueError):
                refuse("state-unreadable", "the state directory's state.json is not a state of this version: nothing is done on a "
                       "state that cannot be read (state.json.bak beside it, when it is there, is the version before the last write: the "
                       "owner looks at both and decides which one stands)")

    @staticmethod
    def parse(raw: bytes) -> Dict[str, Any]:
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict) or data.get("v") != 1 or not isinstance(data.get("steps"), dict) \
                or not isinstance(data.get("facts"), dict) or not isinstance(data.get("names", {}), dict) \
                or not all(isinstance(e, dict) for e in data["steps"].values()):
            raise ValueError
        return data

    def on_disk(self) -> Tuple[Optional[bytes], Dict[str, Any]]:
        """The file as it is now, and what it holds; (None, what this run last knew) when it is gone or cannot be read."""
        try:
            raw = self.path.read_bytes()
            return raw, self.parse(raw)
        except (OSError, ValueError):
            return None, self.base

    def save(self) -> None:
        if self.frozen:
            return
        self._bind()
        self.dir.mkdir(parents=True, exist_ok=True)
        with state_lock(self.path):
            self._write()

    def _bind(self) -> None:
        if "names" not in self.data and self.bound is not None:
            self.data["names"] = dict(self.bound)

    def _write(self) -> None:
        """One write of the file, inside state_lock()."""
        raw = self._take_in()
        if raw is not None:
            try:
                write_atomic(self.path.with_name(self.path.name + ".bak"), raw)
            except OSError:                                         # a copy for the owner's eyes: never what stops a record
                pass
        written = dump(self.data).encode("ascii")
        write_atomic(self.path, written, durable=True)
        self.base = self.parse(written)

    def _take_in(self) -> Optional[bytes]:
        """What another run wrote since this one last read or wrote the file, put into this run's own state; the file's bytes."""
        raw, theirs = self.on_disk()
        if theirs == self.base:
            return raw
        steps, was_steps = self.data["steps"], self.base.get("steps", {})
        for sid, entry in theirs["steps"].items():
            # A RECORD THAT WAS TAKEN BACK STAYS SO: a trip that failed while this run's dry trip ran saw the function fail, whatever
            # this run's own reply said. The step runs again.
            if entry.get("status") == STALE and entry != was_steps.get(sid) and self.status(sid) in ("done", "verified") \
                    and steps[sid] != was_steps.get(sid):
                steps[sid].clear()
                steps[sid].update(copy.deepcopy(entry))
                say("%s: another run took this step's record back meanwhile: it stays `stale`, and the step is applied again" % sid, err=True)
        for part in sorted(set(theirs) | set(self.base)):
            ours, was = self.data.get(part), self.base.get(part)
            if part != "names" and type(ours) is type(theirs.get(part)) and isinstance(ours, (dict, list)):
                _merge(ours, was if was is not None else type(ours)(), copy.deepcopy(theirs[part]))
            elif ours == was and part in theirs:
                self.data[part] = copy.deepcopy(theirs[part])
        self.base = theirs
        return raw

    def refresh(self) -> None:
        """Take in what another run wrote meanwhile: a read that waits for nothing and writes nothing."""
        if not self.frozen:
            self._take_in()

    def status(self, step: str) -> str:
        return str(self.data["steps"].get(step, {}).get("status", "absent"))

    def record(self, step: str, **fields: Any) -> None:
        if fields.get("status") in ("creating", "updating", "deleting") and not self.frozen:
            # what a run records before its first call: the read that finds no other run's change and the write are under one lock
            self.dir.mkdir(parents=True, exist_ok=True)
            with state_lock(self.path):
                if self.on_disk()[1].get("steps", {}).get(step) != self.base.get("steps", {}).get(step):
                    refuse("state-busy", "another run of twinctl changed this step's record since this one read the state: no call of this "
                           "step was sent. Look at `twinctl status`, then print the render again")
                self._enter(step, fields)
                self._bind()
                self._write()
            return
        self._enter(step, fields)
        self.save()

    def _enter(self, step: str, fields: Dict[str, Any]) -> None:
        entry = self.data["steps"].setdefault(step, {})
        entry.update(fields)
        entry["at"] = now()

    def done(self, step: str) -> List[int]:
        return list(self.data["steps"].get(step, {}).get("done", []))

    def sent(self, step: str) -> List[int]:
        """The create calls of a step that were sent, however each ended: the ones that went through (`done`), any whose
        reply was lost, and any the service answered with an error (an error does not say that nothing was made)."""
        return list(self.data["steps"].get(step, {}).get("sent", []))

    def fact(self, name: str) -> Optional[str]:
        value = self.data["facts"].get(name)
        return value if isinstance(value, str) else None

    def learn(self, **facts: str) -> None:
        self.data["facts"].update(facts)
        self.save()

    def forget(self, name: str) -> None:
        if self.data["facts"].pop(name, None) is not None:
            self.save()

    def drop(self, step: str) -> None:
        """Take a step's record out: the state then records nothing made for it."""
        if self.data["steps"].pop(step, None) is not None:
            self.save()


# made here and not yet deleted: what "stands". `updating` is the function's alone, while its code update is not settled
OURS = ("creating", "partial", "created", "unverified", "deleting", "updating")
# What an action's `done` and an owner-made step's `verified` become once a step they stood on is deleted or made
# anew (take_back()): the record is of something that is no longer there. Applied again, it is `done` or `verified`.
STALE = "stale"


# --------------------------------------------------------------------------------------------------- templates, renders

PLACEHOLDER = re.compile(r"@@([A-Z0-9_]+)@@")


class Call(NamedTuple):
    service: str
    op: str
    args: Tuple[str, ...]
    write: bool

    def argv(self) -> List[str]:
        return [self.service, self.op] + list(self.args)


def R(service: str, op: str, *args: str) -> Call:
    return Call(service, op, tuple(args), False)


def W(service: str, op: str, *args: str) -> Call:
    return Call(service, op, tuple(args), True)


class Built(NamedTuple):
    creates: List[Call] = []
    reads: List[Tuple[str, Call]] = []
    deletes: List[Call] = []


class Render:
    """One step's documents and where they are written. A document is a template with every @@NAME@@ filled: a
    string that is one placeholder and nothing else takes the value as it is (a number, a list); a placeholder inside
    a longer string takes a string. Rendered, written out with sorted keys, parsed back, checked. `strict` is a render
    whose create calls may be sent (apply) or are to be judged whole (plan): a file a create takes its content from
    has to be there. A render for a read or a teardown is not strict: it sends no create."""

    def __init__(self, twin: "Twin", step: str, strict: bool = True) -> None:
        self.twin = twin
        self.step = step
        self.strict = strict
        self.dir = twin.render_dir / (("rehearsal-" if twin.n.rehearsal else "") + step)
        self.texts: Dict[str, str] = {}
        self.objs: Dict[str, Any] = {}
        self.provisional: Set[str] = set()
        self.inputs: Dict[str, str] = {}                            # the sha256 of each file a create call uploads, by its key
        self.unfit: Optional[Tuple[str, str]] = None                # why this render is printed and never applied: (a refusal's name, its sentence)
        self.context = twin.n.context()

    def input(self, key: str, what: str) -> Path:
        """A file a create call takes its content from (the signing request, the function's zip). Strict: refused by name
        when the key is unset or the file is not there. Otherwise only its place is taken: `status`, `teardown` and
        `verify-gone` send no create, and a throwaway input that is gone since must not keep a step from being read or
        deleted."""
        n = self.twin.n
        if self.strict:
            path = n.path(key, what)
            try:
                # THE CONTENT, not the path, is what an approval covers: the hash goes into the render's hash, into what is
                # printed and into the state (a zip replaced after the printing was uploaded)
                self.inputs[key] = hashlib.sha256(path.read_bytes()).hexdigest()
            except OSError:
                refuse("input-unreadable", "the file %s names is there and cannot be read: %s" % (key, what))
            return path
        return Path(os.path.expanduser(n.v.get(key, key.lower() + "-is-not-set")))

    def lookup(self, name: str, template: str) -> Any:
        if name in self.context:
            return self.context[name]
        n = self.twin.n
        if name in ("CERT_ID", "CERT_ARN"):
            cert = self.twin.state.fact("certificate_id")
            if cert is None:
                self.provisional.add("certificate")
                cert = PROVISIONAL_CERT_ID
            return cert if name == "CERT_ID" else n.arn("iot", "cert/" + cert)
        if name in ("PULL_CERT_ID", "PULL_CERT_ARN"):                # the pull certificate's, by the same rule
            cert = self.twin.state.fact("pull_certificate_id")
            if cert is None:
                self.provisional.add("pull-certificate")
                cert = PROVISIONAL_CERT_ID
            return cert if name == "PULL_CERT_ID" else n.arn("iot", "cert/" + cert)
        fleet = re.fullmatch(r"FLEET_CERT_(ID|ARN)_([0-9])", name)
        if fleet and int(fleet.group(2)) in FLEET_CARS:             # car k's certificate, by the same rule
            k = int(fleet.group(2))
            cert = self.twin.state.fact("fleet_certificate_id_%d" % k)
            if cert is None:
                self.provisional.add("fleet-certificate-%d" % k)
                cert = PROVISIONAL_CERT_ID
            return cert if fleet.group(1) == "ID" else n.arn("iot", "cert/" + cert)
        if name == "NOTICE_ADDRESS":                                # the twin-only budget's alerts go to it
            if "TWIN_NOTICE_ADDRESS" not in n.v:
                refuse("names-missing", "TWIN_NOTICE_ADDRESS is not set: the twin-only budget's three alerts go to it by e-mail")
            return n.v["TWIN_NOTICE_ADDRESS"]
        if name.startswith("THRESHOLD_"):
            key = name[len("THRESHOLD_"):].lower().replace("_", "-")
            if n.rehearsal:
                return 1
            thresholds = n.thresholds()
            if key not in thresholds:
                refuse("input-unset", "the reading of the rule-side count is not in the names file (TWIN_RULE_COUNT_READING): row 19 "
                       "waits for the account's first readings")
            return thresholds[key]
        if name in ("RULE_COUNT_METRIC", "RULE_COUNT_DIMENSIONS"):
            for key in ROW_19_KEYS:
                if key not in n.v:
                    refuse("input-unset", "%s is not set: row 19 waits for the account's first readings (and an alarm that was made from them is "
                           "read and deleted under them)" % key)
            if name == "RULE_COUNT_METRIC":
                return n.v["TWIN_RULE_COUNT_METRIC"]
            return [{"Name": pair.split("=", 1)[0], "Value": pair.split("=", 1)[1]} for pair in n.v["TWIN_RULE_COUNT_DIMENSIONS"].split(",")]
        refuse("template-placeholder-unknown", "the template %s names a placeholder twinctl has no value for (@@%s@@)" % (template, name))

    def _fill(self, node: Any, template: str) -> Any:
        if isinstance(node, dict):
            out = {}
            for k, v in node.items():
                key = self._fill(k, template)
                if not isinstance(key, str) or key in out:
                    refuse("template-invalid", "the template %s has a key that does not render to one string of its own" % template)
                out[key] = self._fill(v, template)
            return out
        if isinstance(node, list):
            return [self._fill(v, template) for v in node]
        if not isinstance(node, str):
            return node
        whole = PLACEHOLDER.fullmatch(node)
        if whole:
            return self.lookup(whole.group(1), template)

        def one(m: Any) -> str:
            value = self.lookup(m.group(1), template)
            if not isinstance(value, str):
                refuse("template-invalid", "the template %s puts @@%s@@, which is no string, inside a string" % (template, m.group(1)))
            return value

        return PLACEHOLDER.sub(one, node)

    def doc(self, name: str, template: Optional[str] = None, edit: Optional[Callable[[Any], Any]] = None) -> Any:
        """Render templates/<template>.json as the document `name`, check it, keep it."""
        template = template or name
        try:
            raw = json.loads((TEMPLATES / (template + ".json")).read_text(encoding="ascii"))
        except (OSError, ValueError):
            refuse("template-invalid", "the template %s is not there, or is not JSON" % template)
        obj = self._fill(raw, template)
        if edit is not None:
            obj = edit(obj)
        return self.put(name, obj, template)

    def fragment(self, template: str) -> Any:
        """templates/<template>.json filled, and NOT kept as a document of the render: a part another document is made of (the
        operator policy's image transport statements), checked as the document it goes into."""
        try:
            raw = json.loads((TEMPLATES / (template + ".json")).read_text(encoding="ascii"))
        except (OSError, ValueError):
            refuse("template-invalid", "the template %s is not there, or is not JSON" % template)
        return self._fill(raw, template)

    def put(self, name: str, obj: Any, check: Optional[str] = None) -> Any:
        text = dump(obj)
        if "@@" in text or json.loads(text) != obj:
            refuse("template-invalid", "the document %s does not render to JSON that reads back as itself" % name)
        check_document(check or name, obj, self.twin.n)
        self.texts[name] = text
        self.objs[name] = obj
        return obj

    def obj(self, name: str) -> Any:
        return self.objs[name]

    def url(self, name: str) -> str:
        """file://<the document's path>, with forward slashes: what a native Windows CLI opens, and a POSIX one."""
        if name not in self.texts:
            raise KeyError(name)
        return "file://" + (self.dir / (name + ".json")).as_posix()

    def write(self) -> None:
        for name, text in sorted(self.texts.items()):
            write_atomic(self.dir / (name + ".json"), text.encode("ascii"))


def file_url(path: Path, binary: bool = False) -> str:
    return ("fileb://" if binary else "file://") + Path(os.path.abspath(str(path))).as_posix()


# --------------------------------------------------------------------------------------------------- the documents' checks

V = "2012-10-17"
OPERATOR_ALLOW = (
    "iot:CreateCertificateFromCsr", "iot:ListAttachedPolicies", "iot:GetV2LoggingOptions", "iot:SetV2LoggingOptions",
    "iot:DescribeEndpoint", "iot:ListThings", "iot:ListCertificates", "iot:ListPolicies", "iot:ListTopicRules", "iot:ListAuthorizers",
    "iot:ListDomainConfigurations", "s3:ListAllMyBuckets", "s3:GetAccountPublicAccessBlock", "logs:DescribeLogGroups",
    "firehose:ListDeliveryStreams", "glue:GetDatabases", "athena:ListWorkGroups", "lambda:ListFunctions", "sns:ListTopics",
    "cloudwatch:DescribeAlarms", "cloudwatch:GetMetricData", "cloudwatch:ListMetrics", "tag:GetResources",
    "ec2:DescribeSecurityGroups", "cognito-identity:ListIdentityPools",
    "iot:CreateThing", "iot:DescribeThing", "iot:DeleteThing", "iot:ListThingPrincipals", "iot:ListThingPrincipalsV2",
    "iot:AttachThingPrincipal", "iot:DetachThingPrincipal", "iot:GetThingShadow", "iot:UpdateThingShadow", "iot:DeleteThingShadow",
    "iot:ListNamedShadowsForThing", "iot:UpdateCertificate", "iot:AttachPolicy", "iot:DetachPolicy", "iot:DescribeCertificate",
    "iot:DeleteCertificate", "iot:CreateTopicRule", "iot:ReplaceTopicRule", "iot:GetTopicRule", "iot:DeleteTopicRule", "iot:EnableTopicRule",
    "iot:DisableTopicRule", "iot:TagResource", "iot:CreatePolicy", "iot:GetPolicy", "iot:DeletePolicy", "iot:ListTargetsForPolicy",
    "iot:CreatePolicyVersion", "iot:SetDefaultPolicyVersion", "iot:DeletePolicyVersion",
    "iot:DeleteConnection",
    "s3:CreateBucket", "s3:DeleteBucket", "s3:ListBucket", "s3:GetBucketLocation", "s3:PutBucketPublicAccessBlock",
    "s3:GetBucketPublicAccessBlock", "s3:PutBucketOwnershipControls", "s3:GetBucketOwnershipControls", "s3:PutEncryptionConfiguration",
    "s3:GetEncryptionConfiguration", "s3:PutLifecycleConfiguration", "s3:GetLifecycleConfiguration", "s3:PutBucketPolicy",
    "s3:GetBucketPolicy", "s3:GetBucketPolicyStatus", "s3:PutBucketTagging", "s3:GetBucketTagging", "s3:GetBucketVersioning",
    "s3:GetObject", "s3:DeleteObject", "s3:PutObject",
    "logs:CreateLogGroup", "logs:DeleteLogGroup", "logs:PutRetentionPolicy", "logs:CreateLogStream", "logs:DescribeLogStreams",
    "logs:GetLogEvents", "logs:FilterLogEvents", "logs:TagResource",
    "firehose:CreateDeliveryStream", "firehose:DescribeDeliveryStream", "firehose:DeleteDeliveryStream", "firehose:TagDeliveryStream",
    "glue:CreateDatabase", "glue:GetDatabase", "glue:DeleteDatabase", "glue:CreateTable", "glue:GetTable", "glue:DeleteTable",
    "athena:CreateWorkGroup", "athena:GetWorkGroup", "athena:DeleteWorkGroup", "athena:StartQueryExecution", "athena:GetQueryExecution",
    "athena:GetQueryResults", "athena:StopQueryExecution", "athena:TagResource",
    "lambda:CreateFunction", "lambda:GetFunction", "lambda:DeleteFunction", "lambda:InvokeFunction", "lambda:GetPolicy",
    "lambda:RemovePermission", "lambda:PutFunctionConcurrency", "lambda:GetFunctionConcurrency", "lambda:DeleteFunctionConcurrency",
    "lambda:ListFunctionUrlConfigs", "lambda:TagResource", "lambda:AddPermission",
    "sns:CreateTopic", "sns:DeleteTopic", "sns:GetTopicAttributes", "sns:SetTopicAttributes", "sns:ListSubscriptionsByTopic",
    "sns:ConfirmSubscription", "sns:Unsubscribe", "sns:TagResource", "sns:Subscribe",
    "cloudwatch:PutMetricAlarm", "cloudwatch:DeleteAlarms", "cloudwatch:SetAlarmState", "cloudwatch:TagResource",
    "iam:PassRole", "iam:GetRole", "iam:GetRolePolicy", "apigateway:GET",
)
# The Deny of Cognito's identity pools names the three actions that make a pool or give it roles, not the service: an
# explicit Deny wins over the Allow of the same document, and the exit's own check reads the pools. No call of the
# driver reads the user pools or ECR Public, so those two stay whole.
OPERATOR_DENY = (
    "lambda:CreateFunctionUrlConfig", "lambda:UpdateFunctionUrlConfig", "iot:CreateAuthorizer", "iot:UpdateAuthorizer",
    "iot:SetDefaultAuthorizer", "iot:CreateDomainConfiguration", "iot:UpdateDomainConfiguration", "iot:CreateTopicRuleDestination",
    "iot:UpdateTopicRuleDestination", "iot:ConfirmTopicRuleDestination", "apigateway:POST", "apigateway:PUT", "apigateway:PATCH",
    "apigateway:DELETE", "cognito-identity:CreateIdentityPool", "cognito-identity:UpdateIdentityPool",
    "cognito-identity:SetIdentityPoolRoles", "cognito-idp:*", "ecr-public:*", "s3:PutAccountPublicAccessBlock", "s3:PutBucketAcl",
    "s3:PutObjectAcl", "s3:PutObjectVersionAcl", "sns:Subscribe", "lambda:AddPermission",
)
# THE IMAGE TRANSPORT: what the operator role's policy allows in addition, each list rendered only with its key (TWIN_ECR,
# TWIN_PULL_ROLE), so that with neither the render is the one the owner made the role from. Each action on the narrowest resource
# the Service Authorization Reference gives it (the AWS Service Authorization Reference): the ones with no resource type, and the
# account's repository listing (a listing names no repository, so no repository's ARN can hold it), on `*` in Any;
# the repository actions on the twin's repositories (EcrRepositories); the alias's on that one alias (PullRoleAlias); the pull
# role's reads and its PassRole on that one role, a PassRole that names a service only for IoT's two (PullRole;
# IfExists, so the reads, which name none, are not refused). No repository policy, registry policy, replication, pull-through
# cache or scanning WRITE is allowed.
OPERATOR_ALLOW_ECR = (
    "ecr:GetAuthorizationToken", "ecr:DescribeRegistry", "ecr:GetRegistryPolicy", "ecr:DescribePullThroughCacheRules",
    "ecr:GetRegistryScanningConfiguration", "ecr:DescribeRepositories", "ecr-public:DescribeRepositories",
    "ecr:CreateRepository", "ecr:DeleteRepository", "ecr:TagResource", "ecr:PutLifecyclePolicy", "ecr:GetLifecyclePolicy",
    "ecr:DeleteLifecyclePolicy", "ecr:GetRepositoryPolicy", "ecr:ListImages", "ecr:DescribeImages", "ecr:BatchDeleteImage",
    "ecr:BatchCheckLayerAvailability", "ecr:InitiateLayerUpload", "ecr:UploadLayerPart", "ecr:CompleteLayerUpload", "ecr:PutImage",
    "ecr:BatchGetImage",
)
OPERATOR_ALLOW_PULL = ("iot:ListRoleAliases", "iot:CreateRoleAlias", "iot:DescribeRoleAlias", "iot:DeleteRoleAlias", "iam:GetRole",
                       "iam:GetRolePolicy", "iam:PassRole")
# What each policy document allows, and denies: the second copy the templates are held to. An action a template
# gains or loses is refused at every render until this list says the same.
ALLOWS: Dict[str, Tuple[str, ...]] = {
    "device-policy": ("iot:Connect", "iot:Publish", "iot:Subscribe", "iot:Receive"),
    "device-wish-policy": ("iot:Publish", "iot:Subscribe", "iot:Receive"),
    "rule-role-policy": ("firehose:PutRecord",),
    "firehose-role-policy": ("s3:AbortMultipartUpload", "s3:GetBucketLocation", "s3:GetObject", "s3:ListBucket",
                             "s3:ListBucketMultipartUploads", "s3:PutObject", "logs:PutLogEvents"),
    "iot-logging-role-policy": ("logs:CreateLogStream", "logs:PutLogEvents"),
    "breaker-role-policy": ("iot:UpdateCertificate", "iot:DetachPolicy", "iot:DescribeCertificate", "iot:DisableTopicRule",
                            "iot:GetTopicRule", "iot:DeleteConnection", "iot:ListTargetsForPolicy", "logs:CreateLogStream",
                            "logs:PutLogEvents"),
    "operator-role-policy": OPERATOR_ALLOW,
    "bucket-policy": (),
    "topic-policy": ("sns:Publish",),
    "function-policy": ("lambda:InvokeFunction",),
    "function-policy-rule-count": ("lambda:InvokeFunction",),
    "function-policy-cost": ("lambda:InvokeFunction",), "function-policy-pulls": ("lambda:InvokeFunction",),
    # The image transport: the pull role pulls and does nothing else (no BatchImportUpstreamImage, which AWS's pull-only managed policy holds
    # for a pull-through cache); the pull certificate's IoT policy takes the role alias's credentials and nothing else
    "pull-role-policy": ("ecr:GetAuthorizationToken", "ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"),
    "pull-policy": ("iot:AssumeRoleWithCertificate",),
    # the twin-only budget: the operator role's managed policy, reads only, each on the narrowest resource (_check_budget_policy())
    "operator-budget-policy": ("budgets:ViewBudget", "iam:ListAttachedRolePolicies", "iam:GetPolicy", "iam:GetPolicyVersion",
                               "ce:GetCostAndUsage"),
    "operator-erase-policy": ("s3:PutObject",),                     # erase-car's one write, a managed policy of its own (_role_step())
}
DENIES: Dict[str, Tuple[str, ...]] = {"operator-role-policy": OPERATOR_DENY, "bucket-policy": ("s3:*", "s3:PutObject")}
TRUSTS = {"rule-role-trust": "iot.amazonaws.com", "firehose-role-trust": "firehose.amazonaws.com",
          "iot-logging-role-trust": "iot.amazonaws.com", "breaker-role-trust": "lambda.amazonaws.com", "operator-role-trust": "",
          "pull-role-trust": "credentials.iot.amazonaws.com"}


def expected_actions(doc_id: str, n: "Names") -> Tuple[Set[str], Set[str]]:
    """What a policy document allows and denies by the lists above, for these names: the operator role's gains OPERATOR_ALLOW_ECR,
    and its Deny names ECR Public's writes in place of ecr-public:*, with TWIN_ECR=1; it gains OPERATOR_ALLOW_PULL with
    TWIN_PULL_ROLE. Every other document is its lists' alone."""
    allows, denies = set(ALLOWS[doc_id]), set(DENIES.get(doc_id, ()))
    if doc_id == "operator-role-policy":
        if n.ecr:
            allows |= set(OPERATOR_ALLOW_ECR)
            denies = (denies - {"ecr-public:*"}) | set(ECR_PUBLIC_WRITES)
        if n.pull_role:
            allows |= set(OPERATOR_ALLOW_PULL)
        if n.update_code:
            allows.add(UPDATE_ACTION)
        if n.update_config:
            allows.add(CONFIG_ACTION)
    return allows, denies


def wildcard_exceptions(n: Names) -> Dict[Tuple[str, str], Tuple[str, ...]]:
    """THE EXCEPTIONS, here and nowhere else: the resources of an Allow statement that may hold a wildcard, each as the
    exact string it renders to. Everything else with `*` or `?` in an action or a resource is refused. A Deny
    statement is not held to the rule (a wider Deny only refuses more): the operator role's three and the bucket
    policy's two. The list: the operator role's actions that have no resource type, its cert/* and <P>*
    resources, the stream wildcard after a log group's ARN, and a key wildcard after one of the bucket's fixed prefixes,
    without which an object permission cannot be written."""
    p, a, reg = n.prefix, n.account, n.region
    iot = "arn:aws:iot:%s:%s:" % (reg, a)
    logs = "arn:aws:logs:%s:%s:log-group:" % (reg, a)
    fn = "arn:aws:lambda:%s:%s:function:%s*" % (reg, a, p)
    sns = "arn:aws:sns:%s:%s:%s*" % (reg, a, p)
    op = "operator-role-policy"
    out: Dict[Tuple[str, str], Tuple[str, ...]] = {
        (op, "Any"): ("*",),
        (op, "Things"): (iot + "thing/%s*" % p,),
        (op, "Certs"): (iot + "cert/*",),
        (op, "Rules"): (iot + "rule/%s*" % p,),
        (op, "Policies"): (iot + "policy/%s*" % p,),
        (op, "Clients"): (iot + "client/%s*" % p,),
        (op, "Bucket"): ("arn:aws:s3:::%s*" % p,),
        (op, "Results"): (n.bucket_arn + "/athena-results/*",),                    # the one bucket: a `*` of IAM takes `/` too
        (op, "Logs"): (logs + p + "*", logs + "/aws/lambda/" + p + "*", logs + IOT_LOG_GROUP + "*"),
        (op, "Stream"): ("arn:aws:firehose:%s:%s:deliverystream/%s*" % (reg, a, p),),
        # the third: the delete of a database is authorised on every table AND every user-defined function in it (the
        # service authorization reference lists that resource type as required for glue:DeleteDatabase).
        # The twin makes no function; without the resource the teardown's delete could be refused.
        (op, "Glue"): ("arn:aws:glue:%s:%s:database/%s*" % (reg, a, p), "arn:aws:glue:%s:%s:table/%s*/*" % (reg, a, p),
                       "arn:aws:glue:%s:%s:userDefinedFunction/%s*/*" % (reg, a, p)),
        (op, "Workgroup"): ("arn:aws:athena:%s:%s:workgroup/%s*" % (reg, a, p),),
        (op, "Function"): (fn,),
        (op, "AlarmGrant"): (fn,),
        (op, "Topic"): (sns,),
        (op, "EmailSub"): (sns,),
        (op, "Alarms"): ("arn:aws:cloudwatch:%s:%s:alarm:%s*" % (reg, a, p),),
        ("firehose-role-policy", "Objects"): (n.bucket_arn + "/telemetry/*", n.bucket_arn + "/errors/*"),
        ("iot-logging-role-policy", "Logs"): (n.log_group_arn(n.iot_log_group) + ":log-stream:*",),
        ("breaker-role-policy", "Logs"): (n.log_group_arn(n.breaker_log_group) + ":log-stream:*",),
        # what a device may receive is what it may subscribe to, and those five are named one by one; the four of `config` are one string
        # here, which is the room the two conditions take under the policy quota
        ("device-policy", "Receive"): tuple(iot + "topic/$aws/things/%s/shadow/name/config/*" % thing
                                            for thing in [n.thing] + [n.fleet[k] for k in sorted(n.fleet)]),
    }
    # The image transport, each only with its key: the twin's repositories, for the operator's ECR actions and the pull role's
    # two, and nothing else; and the pull role's GetAuthorizationToken, an action with no resource type, on *
    repositories = n.arn("ecr", "repository/%s/*" % ECR_NAMESPACE)
    if n.ecr:
        out[(op, "Ecr")] = (repositories,)
    if n.pull_role:
        out[("pull-role-policy", "PullFromTheTwinsRepositories")] = (repositories,)
        out[("pull-role-policy", "GetTheToken")] = ("*",)
    if n.budget:
        # Cost Explorer's read takes no resource (INFERRED from memory; the Service Authorization Reference is not read here)
        out[("operator-budget-policy", "ReadCostByService")] = ("*",)
    if n.erase:
        out[("operator-erase-policy", "EraseCar")] = (n.bucket_arn + "/telemetry/*", n.bucket_arn + "/errors/*")
    return out


def _listed(value: Any) -> List[Any]:
    return list(value) if isinstance(value, list) else [value]


def canon_policy(doc: Any) -> Any:
    """A policy document in a form two spellings of one policy share: a string for a list of one, the order of a
    list, the case of a condition key. A document that is no policy gives None."""
    try:
        if isinstance(doc, str):
            doc = json.loads(doc)
        statements = []
        for st in _listed(doc["Statement"]):
            c: Dict[str, Any] = {}
            for k, v in st.items():
                if k in ("Action", "NotAction", "Resource", "NotResource"):
                    c[k] = sorted(str(x) for x in _listed(v))
                elif k == "Principal" and isinstance(v, dict):
                    c[k] = {pk: sorted(str(x) for x in _listed(pv)) for pk, pv in v.items()}
                elif k == "Condition":
                    c[k] = {op: {ck.lower(): sorted(str(x).lower() if isinstance(x, bool) else str(x) for x in _listed(cv))
                                 for ck, cv in body.items()} for op, body in v.items()}
                else:
                    c[k] = v
            statements.append(json.dumps(c, sort_keys=True))
        return {"Version": doc.get("Version"), "Statement": sorted(statements)}
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def subset(want: Any, got: Any) -> bool:
    """Whether `got` holds everything `want` says: a reply may carry more keys than the intent, never other values."""
    if isinstance(want, dict):
        return isinstance(got, dict) and all(k in got and subset(v, got[k]) for k, v in want.items())
    if isinstance(want, list):
        if not isinstance(got, list) or len(want) != len(got):
            return False
        left = list(got)
        for w in want:
            for i, g in enumerate(left):
                if subset(w, g):
                    del left[i]
                    break
            else:
                return False
        return True
    if isinstance(want, bool) or isinstance(got, bool):
        return want is got
    if isinstance(want, (int, float)) and isinstance(got, (int, float)):
        return float(want) == float(got)
    return bool(want == got)


def _wild(text: Any) -> bool:
    return not isinstance(text, str) or "*" in text or "?" in text


def check_policy(doc_id: str, obj: Any, n: Names) -> None:
    """A policy document: its statements have a Sid each, its actions are the expected set, and nothing an Allow
    statement names holds a wildcard that is not on the list of exceptions."""
    def bad(why: str) -> NoReturn:
        refuse("document-refused:" + doc_id, why)

    if not isinstance(obj, dict) or obj.get("Version") != V or not isinstance(obj.get("Statement"), list) or not obj["Statement"]:
        bad("it is no policy document of version %s with a list of statements" % V)
    exceptions = wildcard_exceptions(n)
    allows: Set[str] = set()
    denies: Set[str] = set()
    sids: Set[str] = set()
    for i, st in enumerate(obj["Statement"], 1):
        where = "statement %d" % i
        if not isinstance(st, dict) or not isinstance(st.get("Sid"), str) or st["Sid"] in sids or st.get("Effect") not in ("Allow", "Deny"):
            bad("%s has no Sid of its own, or an Effect that is neither Allow nor Deny" % where)
        sids.add(st["Sid"])
        if "Action" not in st or "NotAction" in st:
            bad("%s names its actions by NotAction, or names none" % where)
        actions = _listed(st["Action"])
        if st["Effect"] == "Deny":
            denies.update(str(a) for a in actions)
            continue
        allows.update(str(a) for a in actions)
        if any(_wild(a) for a in actions):
            bad("%s allows an action with a wildcard" % where)
        if "NotResource" in st:
            bad("%s allows by NotResource" % where)
        allowed = exceptions.get((doc_id, st["Sid"]), ())
        for res in _listed(st.get("Resource", [])):
            if _wild(res) and res not in allowed:
                bad("%s allows on a resource with a wildcard that is not on the list of exceptions" % where)
        principal = st.get("Principal")
        if principal is not None and (not isinstance(principal, dict) or any(_wild(p) for v in principal.values() for p in _listed(v))):
            bad("%s allows a wildcard principal" % where)
        if "Resource" not in st and "Principal" not in st:
            bad("%s names neither a resource nor a principal" % where)
    want_allows, want_denies = expected_actions(doc_id, n)
    if allows != want_allows or denies != want_denies:
        bad("its action set is not the expected one (%d allowed, %d denied; expected %d and %d)"
            % (len(allows), len(denies), len(want_allows), len(want_denies)))


def check_trust(doc_id: str, obj: Any, n: Names) -> None:
    def bad(why: str) -> NoReturn:
        refuse("document-refused:" + doc_id, why)

    try:
        st, = obj["Statement"]
        if obj["Version"] != V or st["Effect"] != "Allow" or st["Action"] != "sts:AssumeRole" or set(st) - {"Sid", "Effect", "Principal",
                                                                                                         "Action", "Condition"}:
            raise ValueError
        principal = st["Principal"]
    except (KeyError, TypeError, ValueError):
        bad("it is no trust policy of one Allow statement for sts:AssumeRole")
    service = TRUSTS[doc_id]
    if service:
        if principal != {"Service": service}:
            bad("it does not name the one service")
        if st.get("Condition", {}).get("StringEquals", {}).get("aws:SourceAccount") != n.account:
            bad("it has no source-account condition")
        if doc_id == "rule-role-trust" and st["Condition"].get("ArnLike") != {"aws:SourceArn": n.rule_sources()}:
            bad("it does not admit exactly the topic rules that write with this role")
    elif principal != {"AWS": "arn:aws:iam::%s:root" % n.account}:
        bad("it does not name the account, and only the account")


def _check_own_resource_trust(doc_id: str, obj: Any, n: Names) -> None:
    """The Firehose and breaker roles: for this account, and for the one stream or function when the service sends a source ARN.
    Their guides name none, so one that is not sent refuses nothing: a breaker without its role would stop nothing."""
    check_trust(doc_id, obj, n)
    own = {"firehose-role-trust": n.arn("firehose", "deliverystream/" + n.stream), "breaker-role-trust": n.function_arn + "*"}[doc_id]
    if obj["Statement"][0].get("Condition") != {"StringEquals": {"aws:SourceAccount": n.account}, "ArnLikeIfExists": {"aws:SourceArn": own}}:
        refuse("document-refused:" + doc_id, "it is not held to this account and to the one stream or function when the service names one")


def _check_alarms(doc_id: str, obj: Any, n: Names) -> None:
    def bad(why: str) -> NoReturn:
        refuse("document-refused:" + doc_id, why)

    dims = {"bytes": [("DeliveryStreamName", n.stream)], "records": [("DeliveryStreamName", n.stream)],
            "shadow": [("Protocol", "MQTT")], "publish": [("Protocol", "MQTT")], "errors": [("FunctionName", n.function)]}
    want = {"alarms": list(BREAKER_ALARMS), "alarm-notice": ["errors"], "alarm-rule-count": ["rule-count"],
            "alarms-link-lost": list(LINK_LOST_ALARMS)}[doc_id]
    if n.rehearsal:
        want = ["bytes"]
    if not isinstance(obj, list) or [a.get("Key") if isinstance(a, dict) else None for a in obj] != want:
        bad("it is not the alarms %s, in that order" % ", ".join(want))
    for a in obj:
        key = a["Key"]
        fixed = {"Statistic": "Sum", "Period": 300, "EvaluationPeriods": 1, "DatapointsToAlarm": 1, "TreatMissingData": "notBreaching",
                 "ComparisonOperator": "GreaterThanOrEqualToThreshold", "ActionsEnabled": True, "AlarmName": n.alarm[key]}
        if any(a.get(k) != v or type(a.get(k)) is not type(v) for k, v in fixed.items()):
            bad("the alarm %s is not Sum over 300 s, 1 of 1, at or above its threshold, missing data not breaching, actions enabled" % key)
        if isinstance(a.get("Threshold"), bool) or not isinstance(a.get("Threshold"), int) or a["Threshold"] < 1:
            bad("the alarm %s has no whole threshold of 1 or more" % key)
        # one lost link is enough: a design value, no part of the breaker's thresholds file
        if a["Threshold"] != (1 if n.rehearsal or key in LINK_LOST_ALARMS else n.thresholds().get(key)):
            bad("the alarm %s does not carry its threshold (the thresholds file's; a link-lost alarm's is 1)" % key)
        got = [(d.get("Name"), d.get("Value")) for d in a.get("Dimensions", []) if isinstance(d, dict)]
        if key == "failure" or key in LINK_LOST_ALARMS:
            of = n.rule if key == "failure" else n.link_lost_rule
            ok = len(got) == 2 and got[0] == ("RuleName", of) and got[1][0] == "ActionType" and isinstance(got[1][1], str) \
                and a.get("MetricName") == {"link-lost": "Success"}.get(key, "Failure")
        elif key == "rule-count":
            ok = bool(got) and all(isinstance(x, str) and x for pair in got for x in pair)
        else:
            ok = got == dims[key]
        if not ok or len(got) != len(a.get("Dimensions", [])):
            bad("the alarm %s does not have its dimension set" % key)
        actions = a.get("AlarmActions")
        to_notice_alone = key == "errors" or key in LINK_LOST_ALARMS
        expected = [] if n.rehearsal else [n.topic_arn] if to_notice_alone else [n.function_arn] + ([n.topic_arn] if n.notice else [])
        if actions != expected:
            bad("the alarm %s does not target what it has to (the function, and the notice topic when there is one)" % key)


def _check_math_alarms(doc_id: str, obj: Any, n: Names) -> None:
    """The cost alarms, each held to MATH_ALARMS and to the metrics it is made of: a dimension that names nothing makes an alarm that
    stays silent, and nothing else would say so."""
    def bad(why: str) -> NoReturn:
        refuse("document-refused:" + doc_id, why)

    mqtt = {"Protocol": "MQTT"}
    metrics: Dict[str, List[Tuple[str, str, Dict[str, str]]]] = {
        "publish-rest": [("AWS/IoT", "PublishIn.Success", mqtt), ("AWS/IoT", "TopicMatch", {"RuleName": n.rule}),
                         ("AWS/IoT", "UpdateThingShadow.Accepted", mqtt)],
        "connects": [("AWS/IoT", "Connect.Success", mqtt), ("AWS/IoT", "Subscribe.Success", mqtt)],
        "pulls": [("AWS/ECR", "RepositoryPullCount", {"RepositoryName": "%s/%s" % (ECR_NAMESPACE, x)}) for x in PULLED],
    }
    keys = {"alarms-cost": COST_ALARMS, "alarm-pulls": PULL_ALARMS}[doc_id]
    want = []
    for key in keys:
        expression, period, threshold = MATH_ALARMS[key]
        parts = [{"Id": "m%d" % i, "MetricStat": {"Metric": {"Namespace": ns, "MetricName": name, "Dimensions": [
            {"Name": k, "Value": v} for k, v in dims.items()]}, "Period": period, "Stat": "Sum"}, "ReturnData": False}
            for i, (ns, name, dims) in enumerate(metrics[key], 1)]
        want.append({"Key": key, "AlarmName": n.alarm[key], "Metrics": parts + [{"Id": "e1", "Expression": expression, "Label": key,
                                                                                 "ReturnData": True}],
                     "EvaluationPeriods": 1, "DatapointsToAlarm": 1, "ComparisonOperator": "GreaterThanOrEqualToThreshold",
                     "Threshold": threshold, "TreatMissingData": "notBreaching", "ActionsEnabled": True,
                     "AlarmActions": [n.function_arn] + ([n.topic_arn] if n.notice else [])})
    if json.dumps(obj, sort_keys=True) != json.dumps(want, sort_keys=True):
        bad("it is not the alarms %s with their expression, metrics, period, threshold and targets" % ", ".join(keys))


def _check_function_policy(doc_id: str, obj: Any, n: Names) -> None:
    check_policy(doc_id, obj, n)
    keys = list(BREAKER_ALARMS) if doc_id == "function-policy" else ["rule-count"]
    keys = {"function-policy-cost": list(COST_ALARMS), "function-policy-pulls": list(PULL_ALARMS)}.get(doc_id, keys)
    want = canon_policy({"Version": V, "Statement": [
        {"Sid": "alarm-" + k, "Effect": "Allow", "Principal": {"Service": ALARMS_PRINCIPAL}, "Action": "lambda:InvokeFunction",
         "Resource": n.function_arn, "Condition": {"StringEquals": {"AWS:SourceAccount": n.account},
                                                   "ArnLike": {"AWS:SourceArn": n.alarm_arn(k)}}} for k in keys]})
    if canon_policy(obj) != want:
        refuse("document-refused:" + doc_id, "it is not one statement per alarm, each for the alarms' principal, this account and that "
               "one alarm's ARN")


def _check_exact(expected: Callable[[Names], Any]) -> Callable[[str, Any, Names], None]:
    def check(doc_id: str, obj: Any, n: Names) -> None:
        if obj != expected(n):
            refuse("document-refused:" + doc_id, "it is not the design value it is held to")
    return check


def _check_rule(doc_id: str, obj: Any, n: Names) -> None:
    def bad(why: str) -> NoReturn:
        refuse("document-refused:" + doc_id, why)

    if not isinstance(obj, dict) or set(obj) != {"sql", "awsIotSqlVersion", "ruleDisabled", "actions"}:
        bad("it has other fields than the SQL, its version, ruleDisabled and the actions")
    if obj["ruleDisabled"] is not True:
        bad("the rule is not created disabled")
    actions = obj["actions"]
    if not isinstance(actions, list) or len(actions) != 1 or not isinstance(actions[0], dict) or list(actions[0]) != ["firehose"]:
        bad("it does not have exactly one action, a firehose one")
    fh = actions[0]["firehose"]
    if fh != {"roleArn": n.role_arn(n.rule_role), "deliveryStreamName": n.stream, "separator": "\n", "batchMode": False}:
        bad("the firehose action is not the stream, the rule's role, a newline separator and batchMode false")
    sql = obj["sql"]
    if not isinstance(sql, str) or re.search(r"\bfrom\b", sql, re.I) or "principal(" in sql.lower() or "topic(1) AS thing" not in sql or "*" in sql:
        bad("the SQL has a FROM, names the principal, does not take the thing from the topic, or takes every payload key (*), which could "
            "stand as the thing")


def link_lost_sql(thing: str) -> str:
    """What the link-lost rule takes: the service's own disconnect events of the one client, less the three that are no lost link
    (the client said goodbye; a newer connection of the same client took its place; DeleteConnection, which the breaker calls)."""
    return ("SELECT 'link-lost' AS event, disconnectReason AS reason, clientId AS thing, timestamp AS t_ms, timestamp() AS rx_ms "
            "FROM '$aws/events/presence/disconnected/%s' WHERE clientInitiatedDisconnect = false "
            "AND disconnectReason <> 'DUPLICATE_CLIENTID' AND disconnectReason <> 'API_INITIATED_DISCONNECT'" % thing)


def _check_bucket_policy(doc_id: str, obj: Any, n: Names) -> None:
    check_policy(doc_id, obj, n)
    b = n.bucket_arn
    want = canon_policy({"Version": V, "Statement": [
        {"Sid": "DenyRequestsWithoutTls", "Effect": "Deny", "Principal": "*", "Action": "s3:*", "Resource": [b, b + "/*"],
         "Condition": {"Bool": {"aws:SecureTransport": "false"}}},
        {"Sid": "DenyPutOutsideTheThreePrefixes", "Effect": "Deny", "Principal": "*", "Action": "s3:PutObject",
         "NotResource": [b + "/telemetry/*", b + "/errors/*", b + "/athena-results/*"]}]})
    if canon_policy(obj) != want:
        refuse("document-refused:" + doc_id, "it is not the two Deny statements: requests without TLS, and PutObject outside the three "
               "prefixes")


def _check_topic_policy(doc_id: str, obj: Any, n: Names) -> None:
    check_policy(doc_id, obj, n)
    st = obj["Statement"]
    if len(st) != 1 or st[0].get("Principal") != {"Service": "cloudwatch.amazonaws.com"} or st[0].get("Resource") != n.topic_arn \
            or st[0].get("Condition") != {"StringEquals": {"aws:SourceAccount": n.account}}:
        refuse("document-refused:" + doc_id, "it is not one statement: publish by the alarms' service, from this account")


def mqtt_only(thing: str) -> Dict[str, Any]:
    """The condition of every publish a device's certificate may make: an MQTT connection of its own thing."""
    return {"StringEquals": {"iot:Connection.Thing.ThingName": thing}}


def _check_device_policy(doc_id: str, obj: Any, n: Names, topics: Any = None) -> None:
    """The device policy held to topics.py's topics for the twin's thing, or for car k's: `topics`."""
    check_policy("device-policy", obj, n)
    t = n.topics if topics is None else topics
    iot = "arn:aws:iot:%s:%s:" % (n.region, n.account)
    by_action = {str(st.get("Action")): sorted(_listed(st.get("Resource"))) for st in obj["Statement"]}
    want = {"iot:Connect": [iot + "client/" + t.client_id], "iot:Publish": sorted(iot + "topic/" + x for x in t.publish),
            "iot:Subscribe": sorted(iot + "topicfilter/" + x for x in t.subscribe),
            "iot:Receive": sorted({iot + "topic/" + re.sub(r"(/shadow/name/config/).*", r"\1*", x) for x in t.subscribe})}
    if by_action != want or len(obj["Statement"]) != 4:
        refuse("document-refused:" + doc_id, "its topics are not exactly the connector's (sdv/connector/topics.py)")
    conditions = {str(st.get("Action")): st.get("Condition") for st in obj["Statement"]}
    # a last will and a persistent session are refused: a CONNECT is metered with its will's payload
    if conditions["iot:Connect"] != {"Bool": {"iot:Connection.Thing.IsAttached": "true"}, "ForAllValues:StringEquals": {"iot:ConnectAttributes": []}}:
        refuse("document-refused:" + doc_id, "the connection is not held to an attached thing with neither a last will nor a persistent session")
    # the empty list is the developer guide's own form for "only allow connects using default features" ("Connect policy examples"): any
    # connect attribute, one that comes later too, is outside it. A Null condition beside it would refuse a connect that has none
    # the thing's name is a policy variable of an MQTT connection only (the developer guide, "Thing policy variables"): a publish by
    # HTTPS has none, and is refused. The breaker's alarms count MQTT, and no connection's quota holds an HTTPS client
    if conditions["iot:Publish"] != mqtt_only(t.client_id):
        refuse("document-refused:" + doc_id, "a publish is not held to an MQTT connection of the thing")
    if policy_chars(obj) > IOT_POLICY_MAX_CHARS:
        refuse("document-refused:" + doc_id, "its length without white space is over the IoT policy quota (IOT_POLICY_MAX_CHARS); "
               "no value is printed")


def policy_chars(obj: Any) -> int:
    """A policy document's length as the IoT quota counts it: its compact JSON, with no white space outside the strings by
    construction. White space inside a string is counted: whether the quota leaves it out is not known here, and the
    device policy holds none."""
    return len(json.dumps(obj, separators=(",", ":"), ensure_ascii=False))


CHECKS: Dict[str, Callable[[str, Any, Names], None]] = {
    "device-policy": _check_device_policy, "bucket-policy": _check_bucket_policy, "topic-policy": _check_topic_policy,
    "function-policy": _check_function_policy, "function-policy-rule-count": _check_function_policy,
    "rule-payload": _check_rule, "alarms": _check_alarms, "alarm-notice": _check_alarms, "alarm-rule-count": _check_alarms,
    "alarms-link-lost": _check_alarms,
    "link-lost-rule": _check_exact(lambda n: {
        "sql": link_lost_sql(n.thing), "awsIotSqlVersion": "2016-03-23", "ruleDisabled": False,
        "actions": [{"firehose": {"roleArn": n.role_arn(n.rule_role), "deliveryStreamName": n.stream, "separator": "\n", "batchMode": False}}]}),
    "bucket-public-access-block": _check_exact(lambda n: {"BlockPublicAcls": True, "IgnorePublicAcls": True, "BlockPublicPolicy": True,
                                                         "RestrictPublicBuckets": True}),
    "bucket-encryption": _check_exact(lambda n: {"Rules": [{"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"},
                                                           "BucketKeyEnabled": False}]}),
    "invoke-status": _check_exact(lambda n: {"manual": "status"}),
    "invoke-trip": _check_exact(lambda n: {"manual": "trip"}),
    "invoke-pull-trip": _check_exact(lambda n: {"manual": "trip-pull"}),
}
CHECKS.update({"alarms-cost": _check_math_alarms, "alarm-pulls": _check_math_alarms, "function-policy-cost": _check_function_policy,
               "function-policy-pulls": _check_function_policy})
for _name in ("rule-role-policy", "firehose-role-policy", "iot-logging-role-policy", "breaker-role-policy", "operator-role-policy",
              "operator-erase-policy"):
    CHECKS[_name] = check_policy
for _name in TRUSTS:
    CHECKS[_name] = check_trust
CHECKS["firehose-role-trust"] = CHECKS["breaker-role-trust"] = _check_own_resource_trust


def _check_lifecycle(doc_id: str, obj: Any, n: Names) -> None:
    try:
        got = sorted((r["Filter"]["Prefix"], r["Status"], r.get("Expiration", {}).get("Days"),
                      r.get("AbortIncompleteMultipartUpload", {}).get("DaysAfterInitiation")) for r in obj["Rules"])
    except (KeyError, TypeError):
        got = []
    if got != sorted([("telemetry/", "Enabled", 90, None), ("errors/", "Enabled", 30, None), ("athena-results/", "Enabled", 7, None),
                      ("", "Enabled", None, 1)]):
        refuse("document-refused:" + doc_id, "it is not telemetry/ 90 days, errors/ 30, athena-results/ 7 and incomplete uploads 1")


def _check_stream(doc_id: str, obj: Any, n: Names) -> None:
    ok = (isinstance(obj, dict) and obj.get("BufferingHints") == {"SizeInMBs": 5, "IntervalInSeconds": 300}
          and obj.get("CompressionFormat") == "UNCOMPRESSED" and obj.get("RoleARN") == n.role_arn(n.firehose_role)
          and obj.get("BucketARN") == n.bucket_arn and str(obj.get("Prefix", "")).startswith("telemetry/dt=!{timestamp:")
          and str(obj.get("ErrorOutputPrefix", "")).startswith("errors/!{firehose:error-output-type}/")
          and "ProcessingConfiguration" not in obj and "DynamicPartitioningConfiguration" not in obj
          and obj.get("CloudWatchLoggingOptions") == {"Enabled": True, "LogGroupName": n.firehose_log_group,
                                                      "LogStreamName": n.firehose_log_stream})
    if not ok:
        refuse("document-refused:" + doc_id, "it is not the one S3 destination of row 3 (the bucket, the role, the two prefixes, 300 s and "
               "5 MiB, no compression, no transform)")


def _check_workgroup(doc_id: str, obj: Any, n: Names) -> None:
    if obj != {"ResultConfiguration": {"OutputLocation": "s3://%s/athena-results/" % n.bucket}, "EnforceWorkGroupConfiguration": True,
               "PublishCloudWatchMetricsEnabled": False, "BytesScannedCutoffPerQuery": 100000000}:
        refuse("document-refused:" + doc_id, "it is not the enforced configuration with results under athena-results/ and the 100 MB cutoff")


def _check_environment(doc_id: str, obj: Any, n: Names) -> None:
    if not isinstance(obj, dict) or set(obj) != {"Variables"} \
            or set(obj["Variables"]) - {PULL_VARIABLE} != {"TWIN_CERTIFICATE_ARNS", "TWIN_CLIENT_IDS", "TWIN_RULE", "TWIN_POLICY"}:
        refuse("document-refused:" + doc_id, "it does not hold exactly the variables the function reads")


CHECKS.update({"bucket-lifecycle": _check_lifecycle, "stream-destination": _check_stream, "workgroup-configuration": _check_workgroup,
               "function-environment": _check_environment})


# --- the image transport's documents: each held to the one design value it has

def _check_pull_trust(doc_id: str, obj: Any, n: Names) -> None:
    """The credential provider alone may assume the pull role, for this account and the twin's role alias only: the IoT
    developer guide's confused-deputy example for the credential provider."""
    check_trust(doc_id, obj, n)
    if obj["Statement"][0].get("Condition") != {"StringEquals": {"aws:SourceAccount": n.account},
                                                "ArnLike": {"aws:SourceArn": n.arn("iot", "rolealias/" + ROLE_ALIAS)}}:
        refuse("document-refused:" + doc_id, "it is not held to this account and to the twin's role alias alone")


def _check_pull_role_policy(doc_id: str, obj: Any, n: Names) -> None:
    check_policy(doc_id, obj, n)
    want = canon_policy({"Version": V, "Statement": [
        {"Sid": "GetTheToken", "Effect": "Allow", "Action": "ecr:GetAuthorizationToken", "Resource": "*"},
        {"Sid": "PullFromTheTwinsRepositories", "Effect": "Allow", "Action": ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"],
         "Resource": n.arn("ecr", "repository/%s/*" % ECR_NAMESPACE)}]})
    if canon_policy(obj) != want:
        refuse("document-refused:" + doc_id, "it is not the token on * and the two pull actions on the twin's repositories")


def _check_pull_policy(doc_id: str, obj: Any, n: Names) -> None:
    check_policy(doc_id, obj, n)
    want = canon_policy({"Version": V, "Statement": [{"Sid": "AssumeThePullRoleAlias", "Effect": "Allow", "Action": "iot:AssumeRoleWithCertificate",
                                                      "Resource": n.arn("iot", "rolealias/" + ROLE_ALIAS)}]})
    if canon_policy(obj) != want:
        refuse("document-refused:" + doc_id, "it is not iot:AssumeRoleWithCertificate on the twin's role alias and nothing else")


CHECKS.update({
    "pull-role-trust": _check_pull_trust, "pull-role-policy": _check_pull_role_policy, "pull-policy": _check_pull_policy,
    "repository-encryption": _check_exact(lambda n: {"encryptionType": "AES256"}),
    "repository-lifecycle": _check_exact(lambda n: {"rules": [{
        "rulePriority": 1, "description": "keep the newest %d images of the repository" % LIFECYCLE_KEEP, "action": {"type": "expire"},
        "selection": {"tagStatus": "any", "countType": "imageCountMoreThan", "countNumber": LIFECYCLE_KEEP}}]}),
    "releases-lifecycle": _check_exact(lambda n: {"rules": [{
        "rulePriority": 1, "description": "keep the newest %d test statements; a release statement never expires" % LIFECYCLE_KEEP,
        "action": {"type": "expire"},
        "selection": {"tagStatus": "tagged", "tagPrefixList": ["test-"], "countType": "imageCountMoreThan", "countNumber": LIFECYCLE_KEEP}}]}),
})


def _check_fleet_device_policy(k: int) -> Callable[[str, Any, Names], None]:
    """Car k's device policy, held by _check_device_policy to topics.py's topics for car k's thing."""
    def check(doc_id: str, obj: Any, n: Names) -> None:
        try:
            topics = TOPICS.Topics(n.fleet_thing(k), n.rule)
        except ValueError:
            refuse("names-invalid", "TWIN_FLEET_THING_%d cannot go into a topic (sdv/connector/topics.py)" % k)
        _check_device_policy(doc_id, obj, n, topics)
    return check


CHECKS.update({"fleet-device-policy-%d" % k: _check_fleet_device_policy(k) for k in FLEET_CARS})


def _check_wish_policy(car: int) -> Callable[[str, Any, Names], None]:
    """A car's second policy: topics.py's wish_publish and wish_subscribe for its thing, and nothing else. No right to connect (the
    device policy's, which the breaker detaches), none to write the orders' shadow."""
    def check(doc_id: str, obj: Any, n: Names) -> None:
        check_policy("device-wish-policy", obj, n)
        t = TOPICS.Topics(n.fleet_thing(car) if car else n.thing, n.rule, wish=True)
        iot = "arn:aws:iot:%s:%s:" % (n.region, n.account)
        got = sorted((str(st.get("Action")), sorted(_listed(st.get("Resource")))) for st in obj["Statement"])
        want = sorted([("iot:Publish", sorted(iot + "topic/" + x for x in t.wish_publish)),
                       ("iot:Subscribe", sorted(iot + "topicfilter/" + x for x in t.wish_subscribe)),
                       ("iot:Receive", sorted(iot + "topic/" + x for x in t.wish_subscribe))])
        held = all((st.get("Condition") or {}) == (mqtt_only(t.client_id) if st.get("Action") == "iot:Publish" else {}) for st in obj["Statement"])
        if not held:
            refuse("document-refused:" + doc_id, "a publish is not held to an MQTT connection of the thing, or another right has a condition")
        if got != want or policy_chars(obj) > IOT_POLICY_MAX_CHARS:
            refuse("document-refused:" + doc_id, "it is not exactly the right to read the orders' shadow (sdv/connector/topics.py), or it is "
                   "over the IoT policy quota; no value is printed")
    return check


CHECKS.update({"device-wish-policy-%d" % car: _check_wish_policy(car) for car in (0,) + FLEET_CARS})
CHECKS["wish-shadow"] = _check_exact(lambda n: {"state": {"desired": {"rate_hz": 1}}})


# --- the twin-only budget's documents: each held to the one design value it has

def budget_policy_statements(n: Names) -> List[Dict[str, Any]]:
    """The managed policy's four statements, the second copy its template is held to."""
    return [{"Sid": "ReadTheTwinBudget", "Effect": "Allow", "Action": "budgets:ViewBudget", "Resource": n.budget_arn},
            {"Sid": "ReadTheOperatorRolesAttachments", "Effect": "Allow", "Action": "iam:ListAttachedRolePolicies",
             "Resource": n.role_arn(n.operator_role)},
            {"Sid": "ReadThisPolicy", "Effect": "Allow", "Action": ["iam:GetPolicy", "iam:GetPolicyVersion"], "Resource": n.budget_policy_arn},
            {"Sid": "ReadCostByService", "Effect": "Allow", "Action": "ce:GetCostAndUsage", "Resource": "*"}]


def _check_budget_policy(doc_id: str, obj: Any, n: Names) -> None:
    check_policy(doc_id, obj, n)
    if canon_policy(obj) != canon_policy({"Version": V, "Statement": budget_policy_statements(n)}):
        refuse("document-refused:" + doc_id, "it is not the managed policy's four reads, each on its one resource: the twin's budget, "
               "the operator role's attachments, this policy, and Cost Explorer's cost on *")


def budget_alerts(n: Names) -> List[Dict[str, Any]]:
    """The budget's three ACTUAL alerts, each to the notice address by e-mail and to nothing else."""
    return [{"Notification": {"NotificationType": "ACTUAL", "ComparisonOperator": "GREATER_THAN", "Threshold": p, "ThresholdType": "PERCENTAGE"},
             "Subscribers": [{"SubscriptionType": "EMAIL", "Address": n.v.get("TWIN_NOTICE_ADDRESS")}]} for p in BUDGET_ALERTS]


CHECKS.update({
    "operator-budget-policy": _check_budget_policy,
    "budget": _check_exact(lambda n: {"BudgetName": n.budget_name, "BudgetLimit": {"Amount": "%.1f" % DECIDED_CAP_USD, "Unit": "USD"},
                                      "BudgetType": "COST", "TimeUnit": "MONTHLY", "CostFilters": {"TagKeyValue": ["%s$%s" % (COST_TAG, n.prefix)]},
                                      "CostTypes": {"IncludeCredit": False, "IncludeRefund": False}}),
    "budget-notifications": _check_exact(budget_alerts),
})


def check_document(check: str, obj: Any, n: Names) -> None:
    """The check of the document's own kind; a document with none of its own only has to be JSON without a placeholder."""
    if check in CHECKS:
        CHECKS[check](check, obj, n)


# --------------------------------------------------------------------------------------------------- what a call needs under the operator role

# The IAM action of a call, where it is not the operation's own name in camel case under the CLI's word for the service.
# From memory of the service authorization reference, as the templates' own action names are: the rehearsal is the first contact.
IAM_SERVICE = {"s3api": "s3", "s3control": "s3", "iot-data": "iot", "resourcegroupstaggingapi": "tag", "apigatewayv2": "apigateway"}
IAM_ACTION = {
    ("s3api", "list-buckets"): "s3:ListAllMyBuckets", ("s3api", "list-objects-v2"): "s3:ListBucket", ("s3api", "delete-objects"): "s3:DeleteObject",
    ("s3api", "put-public-access-block"): "s3:PutBucketPublicAccessBlock", ("s3api", "get-public-access-block"): "s3:GetBucketPublicAccessBlock",
    ("s3api", "put-bucket-encryption"): "s3:PutEncryptionConfiguration", ("s3api", "get-bucket-encryption"): "s3:GetEncryptionConfiguration",
    ("s3api", "put-bucket-lifecycle-configuration"): "s3:PutLifecycleConfiguration",
    ("s3api", "get-bucket-lifecycle-configuration"): "s3:GetLifecycleConfiguration",
    ("s3control", "get-public-access-block"): "s3:GetAccountPublicAccessBlock", ("lambda", "invoke"): "lambda:InvokeFunction",
    ("apigateway", "get-rest-apis"): "apigateway:GET", ("apigatewayv2", "get-apis"): "apigateway:GET",
    ("ecr", "get-login-password"): "ecr:GetAuthorizationToken",      # push's login: the CLI's customization over that operation
    ("lambda", "wait"): "lambda:GetFunction",                       # the code update's wait (function-updated-v2) polls get-function
    # Budgets' three reads are authorised by one action; by their names alone they would be budgets:DescribeBudget and two more,
    # which are no IAM actions (from memory of the Service Authorization Reference: not read here)
    ("budgets", "describe-budget"): "budgets:ViewBudget", ("budgets", "describe-notifications-for-budget"): "budgets:ViewBudget",
    ("budgets", "describe-subscribers-for-notification"): "budgets:ViewBudget",
}
IAM_TAGS = {"firehose": "firehose:TagDeliveryStream"}           # a create with tags: every other service's is <service>:TagResource
# The calls that hand a role to a service (iam:PassRole): the service, and the option that carries the role when the
# role is not inside a document the call always gives.
PASSES_ROLE: Dict[Tuple[str, str], Tuple[str, Optional[str]]] = {
    ("iot", "create-topic-rule"): ("iot.amazonaws.com", None), ("iot", "replace-topic-rule"): ("iot.amazonaws.com", None),
    ("iot", "set-v2-logging-options"): ("iot.amazonaws.com", "--role-arn"),
    ("firehose", "create-delivery-stream"): ("firehose.amazonaws.com", None), ("lambda", "create-function"): ("lambda.amazonaws.com", "--role"),
    # The image transport: the role alias hands the pull role to the credential provider (iam:PassRole on the role). Which
    # service name the call passes it to is not read anywhere: the statement that allows it names the one role and both of
    # IoT's names, this one and iot.amazonaws.com
    ("iot", "create-role-alias"): ("credentials.iot.amazonaws.com", "--role-arn")}


def _passes(call: "Call") -> Optional[str]:
    service, option = PASSES_ROLE.get((call.service, call.op), ("", None))
    return service if service and (option is None or option in call.args) else None


def iam_actions(call: "Call") -> Tuple[str, ...]:
    """The IAM actions one call needs: its own, and what its options add (the bucket's ownership, the tags of a create,
    the role it passes). The caller's own identity needs none."""
    if call.service == "sts":
        return ()
    service = IAM_SERVICE.get(call.service, call.service)
    out = [IAM_ACTION.get((call.service, call.op)) or "%s:%s" % (service, "".join(w.capitalize() for w in call.op.split("-")))]
    if call.service == "s3api" and "--object-ownership" in call.args:
        out.append("s3:PutBucketOwnershipControls")
    if "--tags" in call.args:
        out.append(IAM_TAGS.get(call.service, service + ":TagResource"))
    if _passes(call):
        out.append("iam:PassRole")
    return tuple(out)


def _option(call: "Call", name: str) -> Optional[str]:
    return call.args[call.args.index(name) + 1] if name in call.args[:-1] else None


def operator_gaps(policy: Any, calls: Sequence["Call"]) -> List[str]:
    """What the operator role's policy does not let through of `calls`: one line per action and call, with no value in
    it. The owner makes the role by hand from the render, so a call of the driver the role refuses costs a
    second pass through the console; the first render allowed the exit's Cognito read and denied every Cognito
    action, and had no action for one read of the function.

    An explicit Deny wins; an action no Allow statement names is denied. Judged by the action's name (a pattern as
    the service matches one, without case) and by the conditions a call itself settles: the protocol of a
    subscription, the principal of an invoke grant, the service a role is passed to. A condition this function
    cannot settle counts against the call: such a Deny applies, such an Allow does not. RESOURCES ARE NOT MATCHED,
    and every action name here is from memory. So this function knows which ACTIONS a call needs and not which resource
    types an action is authorised on: a statement that names the action and lacks one of its resources passes here
    (the Glue statement had no user-defined-function resource for the database's delete; a reading of the service
    authorization reference found it, and a test of the rendered statement holds it)."""
    statements = [s for s in _listed(policy.get("Statement", []) if isinstance(policy, dict) else []) if isinstance(s, dict)]

    def applies(st: Dict[str, Any], facts: Dict[str, Optional[str]]) -> bool:
        deny = st.get("Effect") == "Deny"
        for kind, body in (st.get("Condition") or {}).items():
            for key, want in (body.items() if isinstance(body, dict) else [("", None)]):
                if key.lower() not in facts or kind not in ("StringEquals", "StringEqualsIfExists", "StringNotEquals"):
                    if not deny:
                        return False
                    continue
                wanted = [str(x) for x in _listed(want)]
                if kind == "StringEqualsIfExists" and facts[key.lower()] is None:      # the call gives no such key
                    continue
                if (facts[key.lower()] in wanted) is not (kind != "StringNotEquals"):
                    return False
        return True

    def names(st: Dict[str, Any], action: str) -> bool:
        return any(fnmatch.fnmatchcase(action.lower(), str(a).lower()) for a in _listed(st.get("Action", [])))

    gaps: List[str] = []
    for call in calls:
        facts = {"sns:protocol": _option(call, "--protocol"), "lambda:principal": _option(call, "--principal"),
                 "iam:passedtoservice": _passes(call)}
        for action in iam_actions(call):
            denying = [st for st in statements if st.get("Effect") == "Deny" and names(st, action) and applies(st, facts)]
            if denying:
                gap = "%s (%s %s) is denied by the statement %s" % (action, call.service, call.op, denying[0].get("Sid"))
            elif not any(st.get("Effect") == "Allow" and names(st, action) and applies(st, facts) for st in statements):
                gap = "%s (%s %s) is allowed by no statement" % (action, call.service, call.op)
            else:
                continue
            if gap not in gaps:
                gaps.append(gap)
    return sorted(gaps)


# --------------------------------------------------------------------------------------------------- the CLI

class Reply(NamedTuple):
    rc: int
    obj: Any
    code: str
    missing: bool


def find_encoded(obj: Any) -> Optional[str]:
    """The name of the first field of ENCODED_REPLY_FIELDS a reply holds, at any depth."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in ENCODED_REPLY_FIELDS:
                return str(k)
            found = find_encoded(v)
            if found:
                return found
    elif isinstance(obj, list):
        for v in obj:
            found = find_encoded(v)
            if found:
                return found
    return None


def more_marker(obj: Any) -> Optional[str]:
    """The name of what in a reply says that the listing goes on (MORE_TOKENS, MORE_FLAGS), or None."""
    if isinstance(obj, dict):
        for key in MORE_TOKENS:
            if isinstance(obj.get(key), str) and obj[key]:
                return key
        for key in MORE_FLAGS:
            if obj.get(key) is True:
                return key
    return None


class Aws:
    """The AWS CLI, by argv, without a shell. The executable is TWIN_AWS (default: aws); a file that ends in .py is
    run with this interpreter, which is how a stub stands in. NO CALL BUT THE READ OF THE CALLER'S IDENTITY IS SENT
    until identified() was called, and a call that writes is refused until arm() was: every command that sends a
    call reads the identity first (require_caller()), `apply` and `teardown` arm the runner once it is the operator
    role's, `trip` once the account is the twin's or could not be read, `plan` never does."""

    def __init__(self, n: Names, state_dir: Path) -> None:
        exe = os.environ.get("TWIN_AWS", "") or "aws"
        self.exe = [sys.executable, exe] if exe.endswith(".py") else [exe]
        self.n = n
        self.replies = state_dir / "replies"
        self.armed = False
        self.known = False
        self.count = 0
        self.stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-%d-%09d" % (os.getpid(), time.time_ns() % 10 ** 9)

    def identified(self) -> None:
        self.known = True

    def arm(self) -> None:
        self.armed = True
        self.known = True

    def _spawn(self, argv: List[str], env: Optional[Dict[str, str]] = None) -> "subprocess.CompletedProcess[bytes]":
        for arg in argv:
            if any(arg == f or arg.startswith(f + "=") for f in FORBIDDEN_OPTIONS):
                refuse("forbidden-option", "a call asks for a reply field that carries encoded text (a function's log tail): no call "
                       "of twinctl does")
        try:
            return subprocess.run(self.exe + argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, env=env,
                                  timeout=900)
        except FileNotFoundError:
            refuse("cli-missing", "the AWS CLI is not found (TWIN_AWS names the executable)")
        except (OSError, subprocess.TimeoutExpired) as e:
            refuse("cli-failed", "the AWS CLI could not be run to its end (%s)" % type(e).__name__)

    def run(self, call: Call, label: str = "") -> Reply:
        """One call under the operator profile. Its raw reply stays in the state directory."""
        if call.write and not self.armed:
            refuse("not-armed", "a call that changes the account was reached without the step that allows it: nothing was sent")
        if not self.known and (call.service, call.op) != ("sts", "get-caller-identity"):
            refuse("caller-not-read", "a call was reached before the caller's identity was read: nothing was sent")
        region = [] if "--region" in call.args else ["--region", self.n.region]
        argv = call.argv() + region + ["--profile", self.n.profile, "--output", "json", "--no-cli-pager"]
        self.replies.mkdir(parents=True, exist_ok=True)             # before the call: an invoke's and a shadow's output file lies there
        if not self.count:
            prune_replies(self.replies)                             # once a run
        done = self._spawn(argv)
        self.count += 1
        base = self.replies / ("%s-%04d-%s-%s%s" % (self.stamp, self.count, call.service, call.op, ("-" + label) if label else ""))
        base.with_name(base.name + ".json").write_bytes(done.stdout)
        err = done.stderr.decode("utf-8", "replace")
        if done.returncode != 0:
            base.with_name(base.name + ".err.txt").write_bytes(done.stderr)
            m = ERROR_CODE.search(err)
            code = m.group(1) if m else "exit-%d" % done.returncode
            missing = code in NOT_FOUND or NOT_FOUND_WORDS.get((call.service, code), "\0") in err
            return Reply(done.returncode, None, code, missing)
        text = done.stdout.decode("utf-8", "replace").strip()
        try:
            obj = json.loads(text) if text else {}
        except ValueError:
            refuse("reply-unreadable", "%s %s answered what is not JSON; the reply is in the state directory" % (call.service, call.op))
        return Reply(0, obj, "", False)

    def read(self, call: Call, label: str = "") -> Any:
        """A read's reply, or None when the thing is not there. Any other failure is a refusal by the service's code, and
        so is a reply that says there is more of it than it holds."""
        if call.write:
            raise AssertionError("a write is not a read")
        reply = self.run(call, label)
        return self._judged(call, reply, label)

    def read_or_denied(self, call: Call, label: str = "") -> Tuple[Any, bool]:
        """As read(), and (None, True) when the service answers that the caller is not allowed the read (DENIED_CODES), which the
        budget's two steps say in its place: for the managed policy's own reads it means that the policy is not attached."""
        if call.write:
            raise AssertionError("a write is not a read")
        reply = self.run(call, label)
        if reply.rc != 0 and reply.code in DENIED_CODES:
            return None, True
        return self._judged(call, reply, label), False

    def _judged(self, call: Call, reply: Reply, label: str) -> Any:
        if reply.rc == 0:
            more = more_marker(reply.obj)
            if more:
                refuse("listing-incomplete", "%s %s answered one page and says there is more (%s): half a listing is not judged, "
                       "and the driver follows no page; the reply is in the state directory" % (call.service, call.op, more))
            return reply.obj
        if self.gone(call, reply, label):
            return None
        refuse("read-failed", "%s %s failed (%s): what cannot be read is not judged; the reply is in the state directory"
               % (call.service, call.op, reply.code))

    def gone(self, call: Call, reply: Reply, label: str = "") -> bool:
        """Whether a call's failure says that the thing is not there: a code of NOT_FOUND, or, for a call of AMBIGUOUS,
        its one code once the listing lacks the name. A listing that is refused, or that says there is more of it,
        settles nothing."""
        if reply.missing:
            return True
        code, option, listing = AMBIGUOUS.get((call.service, call.op), ("", "", ""))
        if not code or reply.code != code or option not in call.args:
            return False
        listed = self.run(LISTINGS[listing][0], label)
        return (listed.rc == 0 and more_marker(listed.obj) is None
                and call.args[call.args.index(option) + 1] not in LISTINGS[listing][1](listed.obj or {}))

    def offline_env(self, render_dir: Path) -> Dict[str, str]:
        """An environment in which the CLI can reach neither a credential nor the network: no AWS_ variable of the
        caller, two empty files as the credentials and the configuration, no instance metadata, and proxies that
        point at the closed local port."""
        d = render_dir / "offline"
        d.mkdir(parents=True, exist_ok=True)
        for name in ("credentials", "config"):
            (d / name).write_bytes(b"")
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("AWS_")
               and k.upper() not in ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY")}
        env.update({"AWS_SHARED_CREDENTIALS_FILE": str(d / "credentials"), "AWS_CONFIG_FILE": str(d / "config"),
                    "AWS_EC2_METADATA_DISABLED": "true", "AWS_PAGER": "", "AWS_MAX_ATTEMPTS": "1",
                    "HTTP_PROXY": OFFLINE_ENDPOINT, "HTTPS_PROXY": OFFLINE_ENDPOINT, "http_proxy": OFFLINE_ENDPOINT,
                    "https_proxy": OFFLINE_ENDPOINT})
        return env

    def offline_control(self, env: Dict[str, str]) -> bool:
        """Whether a real call under the offline settings FAILS, as it must: only then is anything validated."""
        done = self._spawn(["sts", "get-caller-identity", "--region", self.n.region, "--endpoint-url", OFFLINE_ENDPOINT, "--output", "json",
                            "--no-cli-pager"], env)
        return done.returncode != 0

    def validate(self, call: Call, env: Dict[str, str]) -> Tuple[str, str]:
        """The CLI's own reading of one call's arguments, with nothing sent: (verdict, what it said). The verdict is
        `read` (the arguments were read and a sample reply printed), `read, sample fails` (only the options' names, the
        required options and each value's form were read; the CLI's own sample reply then failed its own validation,
        and the model's validation of the call's own arguments never ran), `no skeleton` (the command knows none: not
        read at all) or `refused`."""
        if (call.service, call.op) in SKELETON_UNSUPPORTED:
            return "no skeleton", ""
        where = [] if "--region" in call.args else ["--region", self.n.region]     # a call that names its own region keeps it, as when it is sent
        done = self._spawn(call.argv() + ["--generate-cli-skeleton", "output"] + where + ["--endpoint-url", OFFLINE_ENDPOINT, "--no-cli-pager"],
                           env)
        said = done.stderr.decode("utf-8", "replace").strip()
        if done.returncode == 0:
            return "read", said
        return ("read, sample fails" if sample_only(call, said) else "refused"), said


# --------------------------------------------------------------------------------------------------- the step table

Judge = Callable[["Twin", Render, Dict[str, Any]], Tuple[bool, List[str]]]


class Step:
    def __init__(self, id: str, row: str, title: str, build: Callable[["Twin", Render], Built], judge: Optional[Judge] = None,
                 kind: str = "resource", needs: Sequence[str] = (), rehearse: bool = False, listing: str = "",
                 ready: Optional[Callable[["Twin", Render], Optional[str]]] = None,
                 pre: Optional[Callable[["Twin", Render], Optional[str]]] = None,
                 after: Optional[Callable[["Twin", int, Any], None]] = None, base: Optional[str] = None, changes_set: bool = False) -> None:
        self.id = id
        self.row = row
        self.title = title
        self.build = build
        self.judge = judge
        self.kind = kind                # resource | owner (made by hand) | action (no resource) | appears (no create call) | empty
        #                                 | other (OTHER alone: the calls outside the table; no step of it)
        self.needs = tuple(needs)
        self.rehearse = rehearse
        self.listing = listing
        self.ready = ready              # teardown's precondition: a sentence that refuses, or None
        self.pre = pre                  # apply's precondition
        self.after = after              # what a create call's reply teaches the state (an action's call's too)
        self.base = base                # an `appears` step's teardown base: the step whose resource it is on (the twin's: "thing")
        self.changes_set = changes_set  # its make and its teardown change the breaker's set (take_back_set())


def _policy_of(reply: Any, *path: str) -> Any:
    for key in path:
        reply = reply.get(key) if isinstance(reply, dict) else None
    return reply


def _role_step(id: str, row: str, title: str, role: Callable[[Names], str], needs: Sequence[str] = (), key: str = "TWIN_OPERATOR_ROLE",
               policy: Optional[Callable[["Twin", Render, Any], Any]] = None) -> Step:
    def build(t: "Twin", r: Render) -> Built:
        if not role(t.n):
            # the operator role's step in a stop whose names file gives no usable TWIN_OPERATOR_ROLE (STOP_NEEDS_NOT): `status`
            # then says `not read (names-missing)` in its place, and never reads a role of no name. And the pull role's step that a
            # state keeps in its table with TWIN_PULL_ROLE taken out of the names file
            refuse("names-missing", "%s is not given in the form twinctl takes for it: the role's step is not rendered" % key)

        def trust(obj: Any) -> Any:
            if id == "operator-role" and not t.n.mfa:               # the owner's MFA choice
                obj["Statement"][0].pop("Condition", None)
            return obj

        r.doc(id + "-trust", edit=trust)
        r.doc(id + "-policy", edit=None if policy is None else (lambda obj: policy(t, r, obj)))
        if id == "operator-role" and t.n.erase:
            # A MANAGED POLICY OF ITS OWN: the role's inline policies share one quota that is all but used, and this grant is wanted for
            # one evening. Rendered beside the role's documents and read back by nothing: the role has no read of it
            r.doc("operator-erase-policy")
        name = role(t.n)
        return Built(reads=[("role", R("iam", "get-role", "--role-name", name)),
                            ("policy", R("iam", "get-role-policy", "--role-name", name, "--policy-name", t.n.role_policy_name(name)))])

    def judge(t: "Twin", r: Render, got: Dict[str, Any]) -> Tuple[bool, List[str]]:
        if got["role"] is None:
            return False, []
        diffs = []
        if canon_policy(_policy_of(got["role"], "Role", "AssumeRolePolicyDocument")) != canon_policy(r.obj(id + "-trust")):
            diffs.append("its trust policy is not the render")
        if got["policy"] is None:
            diffs.append("it has no policy of the rendered name")
        elif canon_policy(_policy_of(got["policy"], "PolicyDocument")) != canon_policy(r.obj(id + "-policy")):
            diffs.append("its policy is not the render")
        return True, diffs

    return Step(id, row, title, build, judge, kind="owner", needs=needs)


def _log_group_step(id: str, row: str, title: str, group: Callable[[Names], str], stream: Optional[Callable[[Names], str]] = None,
                    rehearse: bool = False, adopted: bool = False) -> Step:
    """A log group the driver makes. `adopted`: one that was there before the twin and that the owner chose to keep: a
    step of the owner's kind, read and held to the render, never created and never deleted here."""
    def build(t: "Twin", r: Render) -> Built:
        g = group(t.n)
        creates = [W("logs", "create-log-group", "--log-group-name", g, "--tags", "%s=%s" % (t.n.tag_key, t.n.prefix)),
                   W("logs", "put-retention-policy", "--log-group-name", g, "--retention-in-days", str(RETENTION_DAYS))]
        reads = [("groups", R("logs", "describe-log-groups", "--log-group-name-prefix", g))]
        if stream is not None:
            creates.append(W("logs", "create-log-stream", "--log-group-name", g, "--log-stream-name", stream(t.n)))
            reads.append(("streams", R("logs", "describe-log-streams", "--log-group-name", g, "--log-stream-name-prefix", stream(t.n))))
        if adopted:
            return Built([], reads, [])
        return Built(creates, reads, [W("logs", "delete-log-group", "--log-group-name", g)])

    def judge(t: "Twin", r: Render, got: Dict[str, Any]) -> Tuple[bool, List[str]]:
        groups = [x for x in (got["groups"] or {}).get("logGroups", []) if x.get("logGroupName") == group(t.n)]
        if not groups:
            return False, []
        diffs = [] if groups[0].get("retentionInDays") == RETENTION_DAYS else ["its retention is not %d days" % RETENTION_DAYS]
        if stream is not None and not [x for x in (got.get("streams") or {}).get("logStreams", []) if x.get("logStreamName") == stream(t.n)]:
            diffs.append("its log stream is not there")
        return True, diffs

    if adopted:
        return Step(id, row, title, build, judge, kind="owner")
    return Step(id, row, title, build, judge, rehearse=rehearse, listing="log-groups")


def _alarm_step(id: str, row: str, title: str, template: str, needs: Sequence[str], rehearse: bool = False, extra: bool = False,
                state: bool = True, pre: Optional[Callable[["Twin", Render], Optional[str]]] = None) -> Step:
    """`state`: whether an alarm in ALARM is a difference of the step. It is one for the breaker's, which act on a change alone."""
    def intents(t: "Twin", r: Render) -> List[Dict[str, Any]]:
        def edit(obj: Any) -> Any:
            if t.n.rehearsal:
                obj = [dict(a, AlarmActions=[], Threshold=1) for a in obj if a.get("Key") == "bytes"]
            return obj
        r.doc("alarm-tags")
        return list(r.doc(template, edit=edit))

    def build(t: "Twin", r: Render) -> Built:
        creates, names = [], []
        for a in intents(t, r):
            names.append(a["AlarmName"])
            r.put("alarm-%s-dimensions" % a["Key"], a["Dimensions"])
            args = ["--alarm-name", a["AlarmName"], "--namespace", a["Namespace"], "--metric-name", a["MetricName"],
                    "--dimensions", r.url("alarm-%s-dimensions" % a["Key"]), "--statistic", a["Statistic"], "--period", str(a["Period"]),
                    "--evaluation-periods", str(a["EvaluationPeriods"]), "--datapoints-to-alarm", str(a["DatapointsToAlarm"]),
                    "--comparison-operator", a["ComparisonOperator"], "--threshold", str(a["Threshold"]),
                    "--treat-missing-data", a["TreatMissingData"], "--actions-enabled"]
            if a["AlarmActions"]:
                args += ["--alarm-actions"] + list(a["AlarmActions"])
            creates.append(W("cloudwatch", "put-metric-alarm", *(args + ["--tags", r.url("alarm-tags")])))
        deletes = [W("cloudwatch", "delete-alarms", "--alarm-names", *names)]
        if extra:                                                   # row 19: one more statement in the function's policy
            r.doc("function-policy-rule-count")
            n = t.n
            creates.append(W("lambda", "add-permission", "--function-name", n.function, "--statement-id", "alarm-rule-count", "--action",
                             "lambda:InvokeFunction", "--principal", ALARMS_PRINCIPAL, "--source-account", n.account, "--source-arn",
                             n.alarm_arn("rule-count")))
            deletes.insert(0, W("lambda", "remove-permission", "--function-name", n.function, "--statement-id", "alarm-rule-count"))
        return Built(creates, [("alarms", R("cloudwatch", "describe-alarms", "--alarm-names", *names))], deletes)

    def judge(t: "Twin", r: Render, got: Dict[str, Any]) -> Tuple[bool, List[str]]:
        found = {a.get("AlarmName"): a for a in (got["alarms"] or {}).get("MetricAlarms", [])}
        wanted = r.obj(template)
        diffs = []
        for a in wanted:
            have = found.get(a["AlarmName"])
            if have is None:
                diffs.append("the alarm %s is not there" % a["Key"])
                continue
            want = {k: v for k, v in a.items() if k not in ("Key", "AlarmActions")}
            if not subset(want, have) or sorted(have.get("AlarmActions", [])) != sorted(a["AlarmActions"]):
                diffs.append("the alarm %s is not the render" % a["Key"])
            elif state and have.get("StateValue") == "ALARM":
                diffs.append("the alarm %s is in ALARM" % a["Key"])
        present = any(a["AlarmName"] in found for a in wanted)
        return present, diffs if present else []

    return Step(id, row, title, build, judge, needs=needs, rehearse=rehearse, listing="alarms", pre=pre)


def _math_alarm_step(id: str, row: str, title: str, keys: Sequence[str], template: str, statements: str, needs: Sequence[str]) -> Step:
    """Breaker alarms on a sum of metrics, with their statements in the function's policy. The statements go first and are removed last,
    and the proof reads both: an alarm that may not invoke the function stops nothing."""
    def build(t: "Twin", r: Render) -> Built:
        n = t.n
        r.doc("alarm-tags")
        r.doc(statements)
        creates = [W("lambda", "add-permission", "--function-name", n.function, "--statement-id", "alarm-" + k, "--action", "lambda:InvokeFunction",
                     "--principal", ALARMS_PRINCIPAL, "--source-account", n.account, "--source-arn", n.alarm_arn(k)) for k in keys]
        names = []
        for a in r.doc(template):
            names.append(a["AlarmName"])
            r.put("alarm-%s-metrics" % a["Key"], a["Metrics"])
            creates.append(W("cloudwatch", "put-metric-alarm", "--alarm-name", a["AlarmName"], "--metrics", r.url("alarm-%s-metrics" % a["Key"]),
                             "--evaluation-periods", str(a["EvaluationPeriods"]), "--datapoints-to-alarm", str(a["DatapointsToAlarm"]),
                             "--comparison-operator", a["ComparisonOperator"], "--threshold", str(a["Threshold"]), "--treat-missing-data",
                             a["TreatMissingData"], "--actions-enabled", "--alarm-actions", *a["AlarmActions"], "--tags", r.url("alarm-tags")))
        deletes = [W("cloudwatch", "delete-alarms", "--alarm-names", *names)]
        deletes += [W("lambda", "remove-permission", "--function-name", n.function, "--statement-id", "alarm-" + k) for k in keys]
        return Built(creates, [("alarms", R("cloudwatch", "describe-alarms", "--alarm-names", *names)),
                               ("policy", R("lambda", "get-policy", "--function-name", n.function))], deletes)

    def judge(t: "Twin", r: Render, got: Dict[str, Any]) -> Tuple[bool, List[str]]:
        found = {a.get("AlarmName"): a for a in (got["alarms"] or {}).get("MetricAlarms", [])}
        have = set((canon_policy(_policy_of(got["policy"], "Policy")) or {"Statement": []})["Statement"])
        diffs = []
        for a in r.obj(template):
            read = found.get(a["AlarmName"])
            if read is None:
                diffs.append("the alarm %s is not there" % a["Key"])
            elif not subset({k: v for k, v in a.items() if k not in ("Key", "AlarmActions")}, read) \
                    or sorted(read.get("AlarmActions", [])) != sorted(a["AlarmActions"]):
                diffs.append("the alarm %s is not the render" % a["Key"])
            elif read.get("StateValue") == "ALARM":
                diffs.append("the alarm %s is in ALARM" % a["Key"])
        if not set(canon_policy(r.obj(statements))["Statement"]) <= have:
            diffs.append("the function's policy does not hold a statement for each of these alarms")
        present = bool(found) or bool({json.loads(x).get("Sid") for x in have} & {"alarm-" + k for k in keys})
        return present, diffs if present else []

    return Step(id, row, title, build, judge, needs=needs, listing="alarms")


def _invoke(t: "Twin", r: Render, payload: str, label: str) -> Call:
    """A function's invoke. Never with its log tail: the reply's LogResult is base64 of the function's own log, which
    names what the breaker acts on. The function's record is read through the payload's file only."""
    r.doc(payload)
    out = t.state_dir / "replies" / ("payload-%s.json" % label)
    return W("lambda", "invoke", "--function-name", t.n.function, "--cli-binary-format", "raw-in-base64-out", "--payload", r.url(payload),
             str(out.as_posix()))


def _b_bucket(t: "Twin", r: Render) -> Built:
    n, b = t.n, t.n.bucket
    for name in ("bucket-location", "bucket-public-access-block", "bucket-encryption", "bucket-lifecycle", "bucket-policy", "bucket-tagging"):
        r.doc(name)
    return Built(
        [W("s3api", "create-bucket", "--bucket", b, "--create-bucket-configuration", r.url("bucket-location"), "--object-ownership",
           "BucketOwnerEnforced"),
         W("s3api", "put-public-access-block", "--bucket", b, "--public-access-block-configuration", r.url("bucket-public-access-block")),
         W("s3api", "put-bucket-encryption", "--bucket", b, "--server-side-encryption-configuration", r.url("bucket-encryption")),
         W("s3api", "put-bucket-lifecycle-configuration", "--bucket", b, "--lifecycle-configuration", r.url("bucket-lifecycle")),
         W("s3api", "put-bucket-policy", "--bucket", b, "--policy", r.url("bucket-policy")),
         W("s3api", "put-bucket-tagging", "--bucket", b, "--tagging", r.url("bucket-tagging"))],
        [("versioning", R("s3api", "get-bucket-versioning", "--bucket", b)),
         ("block", R("s3api", "get-public-access-block", "--bucket", b)),
         ("ownership", R("s3api", "get-bucket-ownership-controls", "--bucket", b)),
         ("encryption", R("s3api", "get-bucket-encryption", "--bucket", b)),
         ("lifecycle", R("s3api", "get-bucket-lifecycle-configuration", "--bucket", b)),
         ("policy", R("s3api", "get-bucket-policy", "--bucket", b)),
         ("policy-status", R("s3api", "get-bucket-policy-status", "--bucket", b))],
        [W("s3api", "delete-bucket", "--bucket", n.bucket)])


def _j_bucket(t: "Twin", r: Render, got: Dict[str, Any]) -> Tuple[bool, List[str]]:
    if got["versioning"] is None:
        return False, []
    d = []
    if got["versioning"].get("Status") == "Enabled":
        d.append("versioning is on")
    if _policy_of(got["block"], "PublicAccessBlockConfiguration") != r.obj("bucket-public-access-block"):
        d.append("its Block Public Access is not all four")
    if _policy_of(got["ownership"], "OwnershipControls", "Rules") != [{"ObjectOwnership": "BucketOwnerEnforced"}]:
        d.append("its object ownership is not bucket owner enforced")
    if not subset(r.obj("bucket-encryption"), _policy_of(got["encryption"], "ServerSideEncryptionConfiguration")):
        d.append("its encryption is not SSE-S3")
    if not subset(r.obj("bucket-lifecycle")["Rules"], _policy_of(got["lifecycle"], "Rules")):
        d.append("its lifecycle is not the render")
    if canon_policy(_policy_of(got["policy"], "Policy")) != canon_policy(r.obj("bucket-policy")):
        d.append("its policy is not the render")
    if _policy_of(got["policy-status"], "PolicyStatus", "IsPublic") is not False:
        d.append("its policy status does not say it is not public")
    return True, d


def _objects(t: "Twin") -> Optional[List[str]]:
    """The keys the bucket lists, or None when the bucket is not there."""
    got = t.aws.read(c_objects(t))
    return None if got is None else sorted(str(o.get("Key")) for o in got.get("Contents", []) or [])


def _ready_bucket(t: "Twin", r: Render) -> Optional[str]:
    keys = _objects(t)
    if keys:
        return "the bucket holds %d object(s): emptying it is the step bucket-objects, with an approval of its own" % len(keys)
    return None


def _b_stream(t: "Twin", r: Render) -> Built:
    n = t.n
    r.doc("stream-destination")
    r.doc("stream-tags")
    return Built(
        [W("firehose", "create-delivery-stream", "--delivery-stream-name", n.stream, "--delivery-stream-type", "DirectPut",
           "--extended-s3-destination-configuration", r.url("stream-destination"), "--tags", r.url("stream-tags"))],
        [("stream", R("firehose", "describe-delivery-stream", "--delivery-stream-name", n.stream))],
        [W("firehose", "delete-delivery-stream", "--delivery-stream-name", n.stream)])


def _j_stream(t: "Twin", r: Render, got: Dict[str, Any]) -> Tuple[bool, List[str]]:
    d = _policy_of(got["stream"], "DeliveryStreamDescription")
    if d is None:
        return False, []
    diffs = []
    if d.get("DeliveryStreamStatus") != "ACTIVE":
        diffs.append("it is %s, not ACTIVE" % (d.get("DeliveryStreamStatus") if d.get("DeliveryStreamStatus") in ("CREATING", "DELETING")
                                               else "in another state"))
    dests = d.get("Destinations") or []
    want = {k: v for k, v in r.obj("stream-destination").items()}
    s3 = dests[0].get("ExtendedS3DestinationDescription") if len(dests) == 1 else None
    if d.get("DeliveryStreamType") != "DirectPut" or len(dests) != 1 or not subset(want, s3):
        diffs.append("it is not Direct PUT with the one S3 destination of the render")
    # subset() lets through keys the render lacks, and each of these sends records somewhere else as well
    if _policy_of(s3, "S3BackupMode") == "Enabled":
        diffs.append("it has a backup of its records to a second bucket")
    if _policy_of(s3, "ProcessingConfiguration", "Enabled") is True:
        diffs.append("it has a processor between its source and its destination")
    if _policy_of(s3, "DynamicPartitioningConfiguration", "Enabled") is True:
        diffs.append("it has dynamic partitioning")
    return True, diffs


def _live(t: "Twin", step: str) -> bool:
    return t.state.status(step) in OURS


RULE_DIFFERS = "it is not the render"


def _b_rule(t: "Twin", r: Render) -> Built:
    n = t.n
    r.doc("rule-payload")
    return Built(
        [W("iot", "create-topic-rule", "--rule-name", n.rule, "--topic-rule-payload", r.url("rule-payload"), "--tags",
           "%s=%s" % (n.tag_key, n.prefix))],
        [("rule", R("iot", "get-topic-rule", "--rule-name", n.rule))],
        [W("iot", "delete-topic-rule", "--rule-name", n.rule)])


def _j_rule(t: "Twin", r: Render, got: Dict[str, Any]) -> Tuple[bool, List[str]]:
    rule = _policy_of(got["rule"], "rule")
    if rule is None:
        return False, []
    want = dict(r.obj("rule-payload"))
    want.pop("ruleDisabled")
    diffs = [] if subset(want, rule) else [RULE_DIFFERS + " (the SQL, the one firehose action)"]
    if rule.get("errorAction"):                     # a second action, to any destination; subset() lets the key through
        diffs.append("it has an error action")
    live = _live(t, "go-live-rule")
    if rule.get("ruleDisabled") is not (not live):
        diffs.append("it is enabled before go-live" if not live else "it is disabled (tripped, or not live)")
    return True, diffs


def role_admits(trust: Any, account: str, source: str) -> bool:
    """Whether a role's trust, AS READ, lets the IoT service take the role for this topic rule: an Allow whose conditions are none but the
    render's two, the account and the rule's ARN by its exact text."""
    try:
        doc = json.loads(trust) if isinstance(trust, str) else trust
        for s in _listed(doc["Statement"]):
            when = {(op, key): _listed(v) for op, keys in s.get("Condition", {}).items() for key, v in keys.items()}
            if (s.get("Effect") == "Allow" and "iot.amazonaws.com" in _listed(s["Principal"]["Service"]) and "sts:AssumeRole" in _listed(s["Action"])
                    and set(when) == {("StringEquals", "aws:SourceAccount"), ("ArnLike", "aws:SourceArn")}
                    and account in when["StringEquals", "aws:SourceAccount"] and source in when["ArnLike", "aws:SourceArn"]):
                return True
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    return False


def _pre_link_lost_rule(t: "Twin", r: Render) -> Optional[str]:
    n = t.n
    got = t.aws.read(R("iam", "get-role", "--role-name", n.rule_role))
    if not role_admits(_policy_of(got, "Role", "AssumeRolePolicyDocument"), n.account, n.arn("iot", "rule/" + n.link_lost_rule)):
        refuse("rule-role-short", "the rule role, as read, does not admit this rule: the service would refuse the rule's action and no lost link "
               "would be counted. The owner puts the trust of the role's render in its place (`twinctl apply rule-role` prints it, and "
               "then reads it); nothing was sent")
    return None


def counted_alarm_steps(t: "Twin") -> List[str]:
    """The steps whose alarms carry a count of the thresholds file: the five, and row 19's while it stands. (The notice alarm's is held to 1.)"""
    return ["alarms"] + (["rule-count-alarm"] if _live(t, "rule-count-alarm") else [])


def _pre_link_lost_alarms(t: "Twin", r: Render) -> Optional[str]:
    for step in counted_alarm_steps(t):
        present, diffs = observe(t, t.render(t.step(step)))
        if not present or diffs:
            refuse("alarms-not-rendered", "the breaker alarms as read are not their render (%s: %s): they take the thresholds that price these "
                   "two alarms first (`twinctl update-alarms`); nothing was sent" % (step, "; ".join(diffs) or "not found"))
    return None


def _b_link_lost_rule(t: "Twin", r: Render) -> Built:
    n = t.n
    r.doc("link-lost-rule")
    return Built(
        [W("iot", "create-topic-rule", "--rule-name", n.link_lost_rule, "--topic-rule-payload", r.url("link-lost-rule"), "--tags",
           "%s=%s" % (n.tag_key, n.prefix))],
        [("rule", R("iot", "get-topic-rule", "--rule-name", n.link_lost_rule))],
        [W("iot", "delete-topic-rule", "--rule-name", n.link_lost_rule)])


def _j_link_lost_rule(t: "Twin", r: Render, got: Dict[str, Any]) -> Tuple[bool, List[str]]:
    rule = _policy_of(got["rule"], "rule")
    if rule is None:
        return False, []
    want = dict(r.obj("link-lost-rule"))
    want.pop("ruleDisabled")
    diffs = [] if subset(want, rule) else ["it is not the render (the SQL, the one firehose action)"]
    if rule.get("ruleDisabled") is not False:
        diffs.append("it is disabled: no lost link is counted")
    return True, diffs


def _b_thing(t: "Twin", r: Render) -> Built:
    n = t.n
    return Built([W("iot", "create-thing", "--thing-name", n.thing)], [("thing", R("iot", "describe-thing", "--thing-name", n.thing))],
                 [W("iot", "delete-thing", "--thing-name", n.thing)])


def _j_thing(t: "Twin", r: Render, got: Dict[str, Any]) -> Tuple[bool, List[str]]:
    if got["thing"] is None:
        return False, []
    return True, ([] if not got["thing"].get("attributes") else ["it has attributes"])


def _shadows_listed(t: "Twin", thing: Optional[str] = None) -> Optional[List[str]]:
    got = t.aws.read(R("iot-data", "list-named-shadows-for-thing", "--thing-name", t.n.thing if thing is None else thing))
    return None if got is None else sorted(str(x) for x in got.get("results", []) or [])


def _ready_thing(t: "Twin", r: Render) -> Optional[str]:
    listed = _shadows_listed(t)
    if listed:
        return ("%d named shadow(s) are listed for the thing: they are deleted and listed empty first (the step shadows); whether "
                "deleting the thing removes them is not known, and is not tried" % len(listed))
    return None


def _shadow_names(t: "Twin") -> Tuple[str, ...]:
    return (REHEARSAL_SHADOW,) if t.n.rehearsal else SHADOWS


def _b_shadows(t: "Twin", r: Render) -> Built:
    n = t.n
    creates = []
    if n.rehearsal:                                # a named shadow the operator writes on the rehearsal's thing
        r.doc("shadow-rehearsal")
        creates.append(W("iot-data", "update-thing-shadow", "--thing-name", n.thing, "--shadow-name", REHEARSAL_SHADOW,
                         "--cli-binary-format", "raw-in-base64-out", "--payload", r.url("shadow-rehearsal"),
                         (t.state_dir / "replies" / "shadow-written.json").as_posix()))
    deletes = [W("iot-data", "delete-thing-shadow", "--thing-name", n.thing, "--shadow-name", s,
                 (t.state_dir / "replies" / ("shadow-deleted-%s.json" % s)).as_posix()) for s in _shadow_names(t)]
    return Built(creates, [("listed", R("iot-data", "list-named-shadows-for-thing", "--thing-name", n.thing))], deletes)


def _j_shadows(t: "Twin", r: Render, got: Dict[str, Any]) -> Tuple[bool, List[str]]:
    listed = sorted(str(x) for x in (got["listed"] or {}).get("results", []) or [])
    if not listed:
        return False, []
    known = _shadow_names(t) + ((WISH_SHADOW,) if t.n.wish else ())
    extra = [s for s in listed if s not in known]
    return True, (["%d named shadow(s) outside the twin's own" % len(extra)] if extra else [])


def _cert(t: "Twin") -> Tuple[Optional[str], Optional[str]]:
    cert = t.state.fact("certificate_id")
    return cert, (t.n.arn("iot", "cert/" + cert) if cert else None)


UNCONFIRMED = "certificate_id_unconfirmed"


def _own_cert(t: "Twin") -> Tuple[Optional[str], Optional[str]]:
    """The id the certificate's OWN step reads and deletes by: one a create's reply gave under an ARN that is not this
    account's and region's (_after_certificate() refused the reply and kept the id) before the confirmed one. No
    other step stands on an unconfirmed id: it is there so that what a create made can be read and torn down."""
    cert = t.state.fact(UNCONFIRMED) or t.state.fact("certificate_id")
    return cert, (t.n.arn("iot", "cert/" + cert) if cert else None)


def _b_certificate(t: "Twin", r: Render) -> Built:
    n = t.n
    csr = r.input("TWIN_REHEARSAL_CSR" if n.rehearsal else "TWIN_CSR", "the device's signing request, made where its key is made")
    key = "TWIN_REHEARSAL_CERTIFICATE_OUT" if n.rehearsal else "TWIN_CERTIFICATE_OUT"
    if r.strict and key not in n.v:
        refuse("input-unset", "%s is not set: where the certificate's PEM is written" % key)
    out = Path(os.path.expanduser(n.v.get(key, key.lower() + "-is-not-set")))
    if r.strict and REDACT.in_a_work_tree(out):
        refuse("inside-a-work-tree", "the certificate's file would lie inside a work tree: it goes to the device directory")
    cert, _arn = _own_cert(t)
    creates = [W("iot", "create-certificate-from-csr", "--certificate-signing-request", file_url(csr), "--no-set-as-active",
                 "--certificate-pem-outfile", out.as_posix())]
    if cert is None:
        return Built(creates, [], [])
    return Built(creates, [("certificate", R("iot", "describe-certificate", "--certificate-id", cert))],
                 [W("iot", "delete-certificate", "--certificate-id", cert)])


def _j_certificate(t: "Twin", r: Render, got: Dict[str, Any]) -> Tuple[bool, List[str]]:
    d = _policy_of(got.get("certificate"), "certificateDescription")
    if d is None:
        return False, []
    live = _live(t, "go-live-certificate")
    status = d.get("status")
    if status == ("ACTIVE" if live else "INACTIVE"):
        return True, []
    return True, ["it is ACTIVE before go-live" if status == "ACTIVE" else ("it is INACTIVE (tripped, or not live)" if status == "INACTIVE"
                                                                           else "it is neither ACTIVE nor INACTIVE")]


def _after_cert(fact: str, unconfirmed: str, step_id: str) -> Callable[["Twin", int, Any], None]:
    """What a certificate's create teaches the state: its id, under `fact` (the twin's certificate's, or the pull certificate's)."""
    def after(t: "Twin", index: int, reply: Any) -> None:
        cert, arn = (reply or {}).get("certificateId"), (reply or {}).get("certificateArn")
        known = isinstance(cert, str) and re.fullmatch(r"[0-9a-f]{64}", cert) is not None
        if not known or arn != t.n.arn("iot", "cert/" + str(cert)):
            kept = ""
            if known:
                # the create went through and something stands in the account: its id is kept, unconfirmed, for this step's own
                # read and teardown, or no command could delete what only the raw reply names
                t.state.learn(**{unconfirmed: str(cert)})
                t.refresh_literals()
                kept = "; the id it gives is kept, unconfirmed, so that `twinctl teardown %s` reads and deletes what was made" % step_id
            refuse("reply-unreadable", "the reply to the certificate's creation names no certificate of this account and region; the reply "
                   "is in the state directory" + kept)
        t.state.learn(**{fact: str(cert)})
        t.state.forget(unconfirmed)
        t.refresh_literals()
    return after


_after_certificate = _after_cert("certificate_id", UNCONFIRMED, "certificate")
_after_pull_certificate = _after_cert("pull_certificate_id", PULL_UNCONFIRMED, "pull-certificate")


def _attached(t: "Twin") -> Tuple[bool, bool, str]:
    """(the policy is attached to the certificate, the certificate is attached to the thing, its attachment type)."""
    cert, arn = _cert(t)
    if arn is None:
        return False, False, ""
    policies = t.aws.read(R("iot", "list-attached-policies", "--target", arn)) or {}
    principals = t.aws.read(R("iot", "list-thing-principals-v2", "--thing-name", t.n.thing)) or {}
    mine = [p for p in principals.get("thingPrincipalObjects", []) or [] if p.get("principal") == arn]
    return (any(p.get("policyName") == t.n.policy for p in policies.get("policies", []) or []), bool(mine),
            str(mine[0].get("thingPrincipalType")) if mine else "")


def _ready_certificate(t: "Twin", r: Render) -> Optional[str]:
    cert, arn = _own_cert(t)
    if cert is None or arn is None:
        return None
    d = _policy_of(t.aws.read(R("iot", "describe-certificate", "--certificate-id", cert)), "certificateDescription")
    if d is None:
        return None
    if d.get("status") != "INACTIVE":
        return "the certificate is not INACTIVE: it is deactivated first (teardown go-live-certificate, or a trip)"
    policies = t.aws.read(R("iot", "list-attached-policies", "--target", arn)) or {}
    if policies.get("policies"):
        return "a policy is still attached to the certificate: it is detached first (teardown attachments)"
    principals = t.aws.read(R("iot", "list-thing-principals-v2", "--thing-name", t.n.thing)) or {}
    if any(p.get("principal") == arn for p in principals.get("thingPrincipalObjects", []) or []):
        return "the certificate is still attached to the thing: it is detached first (teardown attachments)"
    return None


def _b_policy(t: "Twin", r: Render) -> Built:
    n = t.n
    r.doc("device-policy")
    r.doc("policy-tags")
    return Built([W("iot", "create-policy", "--policy-name", n.policy, "--policy-document", r.url("device-policy"), "--tags",
                    r.url("policy-tags"))],
                 [("policy", R("iot", "get-policy", "--policy-name", n.policy))],
                 [W("iot", "delete-policy", "--policy-name", n.policy)])


def _j_policy(t: "Twin", r: Render, got: Dict[str, Any]) -> Tuple[bool, List[str]]:
    if got["policy"] is None:
        return False, []
    same = canon_policy(got["policy"].get("policyDocument")) == canon_policy(r.obj("device-policy"))
    return True, ([] if same else ["its document is not the render"])


def _ready_policy(t: "Twin", r: Render) -> Optional[str]:
    got = t.aws.read(c_policy_targets(t))
    if got and got.get("targets"):
        return "the policy is still attached to %d target(s): it is detached first (teardown attachments)" % len(got["targets"])
    return None


def _b_attachments(t: "Twin", r: Render) -> Built:
    n = t.n
    arn = r.lookup("CERT_ARN", "attachments")
    reads = [] if "certificate" in r.provisional else [
        ("policies", R("iot", "list-attached-policies", "--target", arn)),
        ("principals", R("iot", "list-thing-principals-v2", "--thing-name", n.thing))]
    return Built(
        [W("iot", "attach-policy", "--policy-name", n.policy, "--target", arn),
         W("iot", "attach-thing-principal", "--thing-name", n.thing, "--principal", arn, "--thing-principal-type", "EXCLUSIVE_THING")],
        reads,
        [W("iot", "detach-thing-principal", "--thing-name", n.thing, "--principal", arn),
         W("iot", "detach-policy", "--policy-name", n.policy, "--target", arn)])


def _j_attachments(t: "Twin", r: Render, got: Dict[str, Any]) -> Tuple[bool, List[str]]:
    _cert_id, arn = _cert(t)
    policy = any(p.get("policyName") == t.n.policy for p in (got.get("policies") or {}).get("policies", []) or [])
    mine = [p for p in (got.get("principals") or {}).get("thingPrincipalObjects", []) or [] if p.get("principal") == arn]
    if not policy and not mine:
        return False, []
    diffs = []
    if not policy:
        diffs.append("the policy is not attached to the certificate (tripped, or half made)")
    if not mine:
        diffs.append("the certificate is not attached to the thing")
    elif mine[0].get("thingPrincipalType") != "EXCLUSIVE_THING":
        diffs.append("the certificate's attachment to the thing is not exclusive")
    return True, diffs


def _b_glue(t: "Twin", r: Render) -> Built:
    n = t.n
    r.doc("glue-database")
    r.doc("glue-table")
    return Built(
        [W("glue", "create-database", "--database-input", r.url("glue-database")),
         W("glue", "create-table", "--database-name", n.glue_database, "--table-input", r.url("glue-table"))],
        [("database", R("glue", "get-database", "--name", n.glue_database)),
         ("table", R("glue", "get-table", "--database-name", n.glue_database, "--name", n.glue_table))],
        [W("glue", "delete-table", "--database-name", n.glue_database, "--name", n.glue_table),
         W("glue", "delete-database", "--name", n.glue_database)])


def _j_glue(t: "Twin", r: Render, got: Dict[str, Any]) -> Tuple[bool, List[str]]:
    if got["database"] is None and got["table"] is None:
        return False, []
    if got["table"] is None:
        return True, ["its table is not there"]
    return True, ([] if subset(r.obj("glue-table"), got["table"].get("Table")) else ["its table is not the render"])


def _b_workgroup(t: "Twin", r: Render) -> Built:
    n = t.n
    r.doc("workgroup-configuration")
    r.doc("workgroup-tags")
    return Built(
        [W("athena", "create-work-group", "--name", n.workgroup, "--configuration", r.url("workgroup-configuration"), "--tags",
           r.url("workgroup-tags"))],
        [("workgroup", R("athena", "get-work-group", "--work-group", n.workgroup))],
        [W("athena", "delete-work-group", "--work-group", n.workgroup, "--recursive-delete-option")])


def _j_workgroup(t: "Twin", r: Render, got: Dict[str, Any]) -> Tuple[bool, List[str]]:
    wg = _policy_of(got["workgroup"], "WorkGroup")
    if wg is None:
        return False, []
    return True, ([] if subset(r.obj("workgroup-configuration"), wg.get("Configuration")) else ["its configuration is not the render"])


def code_sha256(digest: str) -> str:
    """A sha256 given in hex, in the form the service reports a function's code in (CodeSha256): base64 of the digest."""
    return base64.b64encode(bytes.fromhex(digest)).decode("ascii")


def zip_bytes(source: bytes, entry: str = ZIP_ENTRY) -> bytes:
    """THE FUNCTION'S ZIP: one entry, stored (not compressed), with a fixed time (1980-01-01 00:00:00) and a fixed mode (a
    regular file, 0644, made on Unix), no extra field and no comment. The three records are written out here, not by the
    zipfile module, so that the bytes depend on the source alone: not on the interpreter that builds them, its
    version, its platform, the clock or the file's own mode. Two builds give one sha256, and it is known before the
    upload. A source with a carriage return in it is refused: a checkout that converted the line ends would give
    other bytes, and another function than the one that was tested."""
    if b"\r" in source:
        refuse("source-has-a-carriage-return", "the function's source holds a carriage return (a checkout that converts line ends): the zip "
               "is built from the bytes the tests ran on, and from no others")
    name = entry.encode("ascii")
    crc, size = zlib.crc32(source) & 0xFFFFFFFF, len(source)
    time_, date = 0, (0 << 9) | (1 << 5) | 1                        # 00:00:00 on 1980-01-01, the format's first day
    local = struct.pack("<4sHHHHHIIIHH", b"PK\x03\x04", 20, 0, 0, time_, date, crc, size, size, len(name), 0) + name
    central = struct.pack("<4sHHHHHHIIIHHHHHII", b"PK\x01\x02", (3 << 8) | 20, 20, 0, 0, time_, date, crc, size, size, len(name), 0, 0, 0, 0,
                          0o100644 << 16, 0) + name
    end = struct.pack("<4sHHHHIIH", b"PK\x05\x06", 0, 0, 1, 1, len(central), len(local) + size, 0)
    return local + source + central + end


def check_breaker_source(source: bytes) -> None:
    """What `build-breaker` refuses of the source before it is zipped: a file that does not compile or has no function of
    the handler's name at its top (the function would be created and fail at its first invoke), and one that holds a
    literal of the state (the zip would carry an identifier). By the kind and the position, never by the value."""
    wanted = HANDLER.split(".")[1]
    try:
        tree = ast.parse(source.decode("utf-8"))
    except (SyntaxError, UnicodeDecodeError, ValueError):
        tree = None
    if tree is None or not [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == wanted]:
        refuse("source-has-no-handler", "the function's source does not compile, or defines no function `%s` at its top: created from "
               "it, the function would fail at its first invoke" % wanted)
    for kind, values in sorted(OUT.kinds.items()):
        for i, value in enumerate(values, 1):
            if value.encode("utf-8") in source:
                refuse("source-holds-a-literal", "value %d of the kind %s stands in the function's source: the zip would carry an "
                       "identifier (the value is not printed)" % (i, kind))


NOT_THE_BUILD = ("the zip at TWIN_BREAKER_ZIP is NOT the build of the breaker's source as it stands (sdv/cloud/breaker/breaker.py was "
                 "changed since it was built, or the file is another zip)")
CODE_DIFFERS = "its code is not the zip the state records (CodeSha256 differs)"    # the one difference `update-code` lets through


def source_build() -> str:
    """The sha256 of the zip `build-breaker` would write from the breaker's source AS IT STANDS: built in memory, from
    the bytes of the file, by the function that builds the zip. A source that is not there or that cannot be built is
    refused by the name `build-breaker` gives it."""
    try:
        source = BREAKER_SOURCE.read_bytes()
    except OSError:
        refuse("source-missing", "the function's source is not where twinctl reads it from (sdv/cloud/breaker/breaker.py)")
    return hashlib.sha256(zip_bytes(source)).hexdigest()


def _b_function(t: "Twin", r: Render) -> Built:
    n = t.n
    artefact = r.input("TWIN_BREAKER_ZIP", "the breaker function's zip, which `twinctl build-breaker` makes; the function's step is refused "
                                           "until it exists")
    if r.strict and r.inputs["TWIN_BREAKER_ZIP"] != source_build():
        # THE ZIP IS HELD TO THE SOURCE. An approval
        # covers the zip's content, and nothing said whose content it is: after a fix to breaker.py and no rebuild the
        # account ran the old code with no word anywhere. The comparison is of BUILT BYTES, the hash of what lies at the
        # path against the hash of what `build-breaker` would write now: no path, no time. The render is still printed
        # (it says which it is); it is never applied, and `plan` refuses the step by the same name
        r.unfit = ("zip-not-the-source", NOT_THE_BUILD + ": the function would run code that is not the source's. `twinctl "
                   "build-breaker` builds it again; nothing was sent")
    cars = fleet_set(t)                                             # the breaker's set takes the environment and the time-out
    r.doc("function-environment", edit=lambda obj: _environment_for(t, r, obj, cars))
    r.doc("function-tags")
    return Built(
        [W("lambda", "create-function", "--function-name", n.function, "--runtime", "python3.12", "--architectures", "arm64", "--handler",
           HANDLER, "--role", n.role_arn(n.breaker_role), "--zip-file", file_url(artefact, binary=True), "--memory-size", "128",
           "--timeout", str(function_timeout(1 + len(cars))), "--environment", r.url("function-environment"), "--tags", r.url("function-tags"))],
        [("function", R("lambda", "get-function", "--function-name", n.function)),
         ("urls", R("lambda", "list-function-url-configs", "--function-name", n.function))],
        [W("lambda", "delete-function", "--function-name", n.function)])


def _j_function(t: "Twin", r: Render, got: Dict[str, Any]) -> Tuple[bool, List[str]]:
    c = _policy_of(got["function"], "Configuration")
    if c is None:
        return False, []
    n = t.n
    diffs = []
    want = {"Runtime": "python3.12", "Handler": HANDLER, "Role": n.role_arn(n.breaker_role), "MemorySize": 128,
            "Timeout": function_timeout(1 + len(fleet_set(t))), "Architectures": ["arm64"]}
    if not subset(want, c):
        diffs.append("its configuration is not the render (runtime, architecture, handler, role, memory, time-out)")
    # held to the hash the state RECORDED when the function was made, which is the one the approved render printed: never to
    # whatever lies at the path when the read is made
    recorded = recorded_input(t, "function", "TWIN_BREAKER_ZIP")
    if recorded is None:
        diffs.append("its code cannot be compared: the state records no hash of the zip it was made from")
    elif c.get("CodeSha256") != code_sha256(recorded):
        diffs.append(CODE_DIFFERS)
    if _policy_of(c, "Environment", "Variables") != r.obj("function-environment")["Variables"]:
        diffs.append("its environment is not the render")
    if c.get("Layers") or _policy_of(c, "VpcConfig", "SubnetIds"):
        diffs.append("it has a layer or a VPC")
    if (got.get("urls") or {}).get("FunctionUrlConfigs"):
        diffs.append("it has a function URL")
    return True, diffs


def recorded_input(t: "Twin", step_id: str, key: str) -> Optional[str]:
    """The sha256 the state recorded for a file a step's create uploaded, or None."""
    value = (t.state.data["steps"].get(step_id, {}).get("inputs") or {}).get(key)
    return value if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) else None


def input_diffs(t: "Twin", rd: "Rendered") -> List[str]:
    """What a step that STANDS is not, of the render as it is printed now. A file a create uploads is in the render by its
    content, and the step was made from the content the state recorded: another file at the path is another render, and
    its approval is not answered "already made, as rendered" of a function, or a certificate, that was made from the
    first one (after a rebuilt zip the owner read "as rendered" under the new hash and went on
    to the dry trip with the old code). A state that records no hash for the step cannot say which file it was made
    from, and that is said too."""
    out = []
    for key, content in sorted(rd.render.inputs.items()):
        recorded = recorded_input(t, rd.step.id, key)
        if recorded is None:
            out.append("the state records no hash of the file %s names: whether it is the one this step was made from cannot be said" % key)
        elif recorded != content:
            out.append("the file %s names is not the one this step was made from (its sha256 is not the one the state records)" % key)
    return out


def source_note(t: "Twin") -> str:
    """What `status` adds to the function's line when the breaker's source has changed since the build the function was
    made from: the recorded hash of that zip against the hash of what `build-breaker` would write now. A WORD AND NO
    FAILURE: the account still runs what was approved, and the function is held to the recorded hash either way."""
    recorded = recorded_input(t, "function", "TWIN_BREAKER_ZIP")
    if recorded is None:
        return ""
    try:
        now = source_build()
    except TwinError:
        return " (the breaker's source cannot be built as it stands: whether it changed since the build this function was made from is not said)"
    return "" if now == recorded else (" (the breaker's source has changed since the build this function was made from: the account runs "
                                       "the code that was approved; `build-breaker`, then `twinctl update-code function`, put the new one there)")


def zip_note(t: "Twin") -> str:
    """What `status` adds to the function's line when the file at the zip's path is no longer the one the function was made
    from. No difference of the function: it is held to the recorded hash either way."""
    recorded = recorded_input(t, "function", "TWIN_BREAKER_ZIP")
    if recorded is None:
        return ""
    path = Path(os.path.expanduser(t.n.v.get("TWIN_BREAKER_ZIP", "")))
    try:
        same = "TWIN_BREAKER_ZIP" in t.n.v and hashlib.sha256(path.read_bytes()).hexdigest() == recorded
    except OSError:
        return " (the zip is no longer at its path; the function is held to the sha256 the state records)"
    return "" if same else " (the zip at its path is not the one it was made from; the function is held to the sha256 the state records)"


# --- the function's code replaced in place (`update-code function`): its render, and the operator policy's grant for it

UPDATE_ACTION = "lambda:UpdateFunctionCode"
CONFIG_ACTION = "lambda:UpdateFunctionConfiguration"            # `update-config function`'s, beside the code's
RUN_AGAIN = ("function-status", "dry-trip")     # what ran on the code that was there (README: after a rebuilt zip they run again)


def update_grant(state: State) -> bool:
    """WHETHER THE OPERATOR POLICY HOLDS THE CODE UPDATE'S ACTION: while an update is due, that is while the function stands on
    another zip than the one `build-breaker` would write from the source as it stands, and for good once a code update is on
    record (the role the owner changed keeps it). Not otherwise: every render is then the one the owner made the role from, as
    The image transport's grants are there only with their keys. A source that cannot be built makes no update due."""
    entry = state.data["steps"].get("function", {})
    if entry.get("code_updates"):
        return True
    return code_update_due(state)


def config_grant(t: "Twin") -> bool:
    """WHETHER THE OPERATOR POLICY HOLDS THE CONFIGURATION UPDATE'S ACTION: while a step that changes the breaker's set can be in the
    table (a fleet car's, the pull steps, the orders' shadow's), or a configuration update is on record (settled, or `updating`), as
    update_grant() decides for the code's. Not otherwise."""
    entry = t.state.data["steps"].get("function", {})
    update = entry.get("update")
    return bool(t.fleet_cars or t.n.pulls or t.n.wish or entry.get("config_updates")
                or (isinstance(update, dict) and update.get("kind") == "config"))


def _grant_update(obj: Any, action: str = UPDATE_ACTION) -> Any:
    """The operator policy with an update's action in its statement Function (the twin's functions, by the prefix)."""
    try:
        function, = [s for s in obj["Statement"] if s["Sid"] == "Function"]
        function["Action"] = list(function["Action"]) + [action]
    except (KeyError, TypeError, ValueError):
        refuse("template-invalid", "the operator policy's template has no one statement Function for the update's action")
    return obj


def _b_function_code(t: "Twin", r: Render) -> Built:
    """`update-code function`: the code alone replaced by the zip at TWIN_BREAKER_ZIP (no name, role, configuration, concurrency,
    policy or alarm is in the call), the CLI's wait until the update is complete (function-updated-v2, which polls get-function:
    from memory of the CLI), and the read-back. The zip is held to the source as `apply function` holds it."""
    n = t.n
    artefact = r.input("TWIN_BREAKER_ZIP", "the breaker function's zip, which `twinctl build-breaker` makes; the code update is refused "
                                           "until it exists")
    if r.strict and source_build() != r.inputs["TWIN_BREAKER_ZIP"]:
        r.unfit = ("zip-not-the-source", NOT_THE_BUILD + ": the function would run code that is not the source's. `twinctl "
                   "build-breaker` builds it again; nothing was sent")
    return Built([W("lambda", "update-function-code", "--function-name", n.function, "--zip-file", file_url(artefact, binary=True)),
                  R("lambda", "wait", "function-updated-v2", "--function-name", n.function)],
                 [("function", R("lambda", "get-function", "--function-name", n.function))])


# Not a step of the table (no teardown, no status line, no listing): `update-code function` renders it, and `plan` walks it while
# the operator policy holds its action (update_grant()). Its approval is `function-code:HASH`.
FUNCTION_CODE = Step("function-code", "13", "the function's code replaced in place by the zip at TWIN_BREAKER_ZIP, then read back",
                     _b_function_code, None, kind="update", needs=("function",))


def _b_function_config(t: "Twin", r: Render) -> Built:
    """`update-config function`: the function's time-out and environment replaced in place by the function's
    render for the breaker's set (no code, name, role, memory, concurrency, policy or alarm is in the call), the CLI's wait until
    the update is complete, and the read-back."""
    n = t.n
    cars = fleet_set(t)
    r.doc("function-environment", edit=lambda obj: _environment_for(t, r, obj, cars))
    return Built([W("lambda", "update-function-configuration", "--function-name", n.function, "--timeout", str(function_timeout(1 + len(cars))),
                    "--environment", r.url("function-environment")),
                  R("lambda", "wait", "function-updated-v2", "--function-name", n.function)],
                 [("function", R("lambda", "get-function", "--function-name", n.function))])


# A sibling of FUNCTION_CODE, outside the table as it is: `update-config function` renders it, and `plan` walks it while the operator
# policy holds its action (config_grant()). Its approval is `function-config:HASH`.
FUNCTION_CONFIG = Step("function-config", "13", "the function's time-out and environment replaced in place by the set's, then read back",
                       _b_function_config, None, kind="update", needs=("function",))


def _b_concurrency(t: "Twin", r: Render) -> Built:
    n = t.n
    return Built([W("lambda", "put-function-concurrency", "--function-name", n.function, "--reserved-concurrent-executions", "1")],
                 [("concurrency", R("lambda", "get-function-concurrency", "--function-name", n.function))],
                 [W("lambda", "delete-function-concurrency", "--function-name", n.function)])


def _j_concurrency(t: "Twin", r: Render, got: Dict[str, Any]) -> Tuple[bool, List[str]]:
    value = (got["concurrency"] or {}).get("ReservedConcurrentExecutions")
    if value is None:
        return False, []
    return True, ([] if value == 1 else ["its reserved concurrency is not 1"])


def _b_function_policy(t: "Twin", r: Render) -> Built:
    n = t.n
    r.doc("function-policy")
    creates = [W("lambda", "add-permission", "--function-name", n.function, "--statement-id", "alarm-" + k, "--action", "lambda:InvokeFunction",
                 "--principal", ALARMS_PRINCIPAL, "--source-account", n.account, "--source-arn", n.alarm_arn(k)) for k in BREAKER_ALARMS]
    deletes = [W("lambda", "remove-permission", "--function-name", n.function, "--statement-id", "alarm-" + k) for k in BREAKER_ALARMS]
    return Built(creates, [("policy", R("lambda", "get-policy", "--function-name", n.function))], deletes)


def _j_function_policy(t: "Twin", r: Render, got: Dict[str, Any]) -> Tuple[bool, List[str]]:
    have = canon_policy(_policy_of(got["policy"], "Policy"))
    if got["policy"] is None or have is None or not have["Statement"]:
        return False, []
    want = canon_policy(r.obj("function-policy"))
    extra = set(have["Statement"]) - set(want["Statement"])
    if _live(t, "rule-count-alarm"):
        extra = {s for s in extra if json.loads(s).get("Sid") != "alarm-rule-count"}
    theirs = cost_alarm_keys(t) + (list(PULL_ALARMS) if _live(t, "pull-alarm") else [])
    extra = {s for s in extra if json.loads(s).get("Sid") not in {"alarm-" + k for k in theirs}}                 # their own steps' to judge
    if extra or set(want["Statement"]) - set(have["Statement"]):
        return True, ["it is not one statement per breaker alarm and nothing else"]
    return True, []


def _b_topic(t: "Twin", r: Render) -> Built:
    """The notice topic, its explicit policy and the owner's e-mail subscription: row 15 is one row. The subscription
    has no delete call of its own: it goes with the topic (a pending one has no ARN to unsubscribe by). The
    rehearsal's topic has no subscription."""
    n = t.n
    r.doc("topic-policy")
    r.doc("topic-tags")
    creates = [W("sns", "create-topic", "--name", n.topic, "--tags", r.url("topic-tags")),
               W("sns", "set-topic-attributes", "--topic-arn", n.topic_arn, "--attribute-name", "Policy", "--attribute-value",
                 r.url("topic-policy"))]
    reads = [("topic", R("sns", "get-topic-attributes", "--topic-arn", n.topic_arn))]
    if not n.rehearsal:
        if "TWIN_NOTICE_ADDRESS" not in n.v:
            refuse("input-unset", "TWIN_NOTICE_ADDRESS is not set: the owner gives the notice's address at this step")
        creates.append(W("sns", "subscribe", "--topic-arn", n.topic_arn, "--protocol", "email", "--notification-endpoint",
                         n.v["TWIN_NOTICE_ADDRESS"]))
        reads.append(("subscriptions", R("sns", "list-subscriptions-by-topic", "--topic-arn", n.topic_arn)))
    return Built(creates, reads, [W("sns", "delete-topic", "--topic-arn", n.topic_arn)])


def _j_topic(t: "Twin", r: Render, got: Dict[str, Any]) -> Tuple[bool, List[str]]:
    if got["topic"] is None:
        return False, []
    diffs = []
    if canon_policy(_policy_of(got["topic"], "Attributes", "Policy")) != canon_policy(r.obj("topic-policy")):
        diffs.append("its policy is not the render")
    if not t.n.rehearsal:
        subs = (got.get("subscriptions") or {}).get("Subscriptions", []) or []
        if len(subs) != 1 or subs[0].get("Protocol") != "email" or subs[0].get("Endpoint") != t.n.v.get("TWIN_NOTICE_ADDRESS"):
            diffs.append("it does not have the one e-mail subscription of the owner's address")
        elif not str(subs[0].get("SubscriptionArn", "")).startswith("arn:"):
            diffs.append("its subscription waits for the owner's confirmation (sns confirm-subscription, with authenticated unsubscribe)")
    return True, diffs


def _b_iot_logging(t: "Twin", r: Render) -> Built:
    n = t.n
    return Built([W("iot", "set-v2-logging-options", "--role-arn", n.role_arn(n.iot_logging_role), "--default-log-level", "ERROR",
                    "--no-disable-all-logs")],
                 [("logging", R("iot", "get-v2-logging-options"))],
                 [W("iot", "set-v2-logging-options", "--disable-all-logs")])


def _j_iot_logging(t: "Twin", r: Render, got: Dict[str, Any]) -> Tuple[bool, List[str]]:
    lg = got["logging"]
    if not lg or lg.get("disableAllLogs") is True or not lg.get("roleArn"):
        return False, []
    same = lg.get("roleArn") == t.n.role_arn(t.n.iot_logging_role) and lg.get("defaultLogLevel") == "ERROR"
    return True, ([] if same else ["it is not ERROR with the owner-made role"])


def _alarm_states(t: "Twin", keys: Sequence[str]) -> Dict[str, Optional[Dict[str, Any]]]:
    got = t.aws.read(R("cloudwatch", "describe-alarms", "--alarm-names", *[t.n.alarm[k] for k in keys])) or {}
    found = {a.get("AlarmName"): a for a in got.get("MetricAlarms", []) or []}
    return {k: found.get(t.n.alarm[k]) for k in keys}


def cost_alarm_keys(t: "Twin") -> List[str]:
    """The cost alarms, once their step stands."""
    return list(COST_ALARMS) if _live(t, "cost-alarms") else []


def breaker_alarm_keys(t: "Twin") -> List[str]:
    """The alarms that cut the cars. `pulls` is none of them: it cuts the pull certificate alone."""
    return list(BREAKER_ALARMS) + (["rule-count"] if _live(t, "rule-count-alarm") else []) + cost_alarm_keys(t)


def _stamp(value: Any) -> Optional[datetime.datetime]:
    """A timestamp of a reply (ISO 8601 with its offset), or None."""
    try:
        got = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return got if got.tzinfo is not None else None


def alarm_data(t: "Twin", key: str, alarm: Dict[str, Any]) -> Tuple[Optional[int], int, str]:
    """WHAT AN HOUR'S OR A DAY'S ALARM IN ALARM HAS COUNTED SINCE IT CHANGED: (the count, the seconds it was read over, the words for it),
    or (None, 0, why it cannot be said). Such an alarm keeps ALARM for its evaluation range while no new data point comes, so its state
    is no word on the present. Its own metrics are read by the minute, from GRACE_S after the change to GRACE_S before
    now, and summed here term by term: a term with no data point counts nothing. A reply that is not complete is no count."""
    since = _stamp(alarm.get("StateTransitionedTimestamp") or alarm.get("StateUpdatedTimestamp"))
    if since is None:
        return None, 0, "the reply gives no time of its change"
    minute = datetime.timedelta(minutes=1)
    zero = datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc)
    start = since + datetime.timedelta(seconds=GRACE_S)
    start += (zero - start) % minute                                # up to the minute
    end = datetime.datetime.fromtimestamp(time.time(), datetime.timezone.utc) - datetime.timedelta(seconds=GRACE_S)
    end -= (end - zero) % minute
    seconds = int((end - start).total_seconds())
    if seconds < WINDOW_S:
        return None, 0, "less than %d minutes of data can be read since its change; it is read again later" % (WINDOW_S // 60)
    r = Render(t, "alarm-data", strict=False)
    rendered, = [a for a in r.doc("alarm-pulls" if key in PULL_ALARMS else "alarms-cost") if a["Key"] == key]
    terms = [m for m in rendered["Metrics"] if "MetricStat" in m]
    r.put("alarm-data-%s" % key, [{"Id": m["Id"], "MetricStat": dict(m["MetricStat"], Period=60), "ReturnData": True} for m in terms])
    r.write()
    got = t.aws.read(c_metric_data(r.url("alarm-data-%s" % key), start, end)) or {}
    results = {x.get("Id"): x for x in got.get("MetricDataResults", []) or [] if isinstance(x, dict)}
    if got.get("NextToken") or set(results) != {m["Id"] for m in terms} \
            or any(x.get("StatusCode") != "Complete" or not isinstance(x.get("Values"), list) for x in results.values()):
        return None, 0, "the metrics' reply is not complete"
    count = int(sum(sign * sum(results[m["Id"]]["Values"]) for sign, m in zip(MATH_SIGNS[key], terms)))
    return count, seconds, "%d counted from %s to %s" % (count, start.strftime("%H:%M"), end.strftime("%H:%M UTC, %Y-%m-%d"))


def c_metric_data(queries: str, start: datetime.datetime, end: datetime.datetime) -> Call:
    form = "%Y-%m-%dT%H:%M:%SZ"
    return R("cloudwatch", "get-metric-data", "--metric-data-queries", queries,
             "--start-time", start.strftime(form), "--end-time", end.strftime(form))


def quiet_since(t: "Twin", key: str, alarm: Dict[str, Any]) -> Tuple[bool, str]:
    """Whether an alarm on a sum that stands in ALARM is let pass by the data since its change: the count is under the threshold's share of
    the time read (a tenth of an hour, a tenth of the hour's threshold). Only COST_ALARMS and PULL_ALARMS: a five-minute alarm is OK
    again by itself."""
    count, seconds, words = alarm_data(t, key, alarm)
    if count is None:
        return False, words
    _expression, period, threshold = MATH_ALARMS[key]
    if count * period >= threshold * seconds:
        return False, words + ", at or over the threshold's share of that time: the cause goes on"
    return True, words + ", under the threshold's share of that time"


STAYS = "it acts on a change alone, so until it reads OK again it cuts nothing, and the other alarms stand alone"


def passed_alarms(t: "Twin", states: Dict[str, Optional[Dict[str, Any]]]) -> Dict[str, str]:
    """The alarms on sums that stand in ALARM and are let pass by the data since (quiet_since()), each with its reason. SAID HERE, each
    time one is let pass."""
    out: Dict[str, str] = {}
    for key, a in states.items():
        if key in MATH_ALARMS and a is not None and a.get("StateValue") == "ALARM":
            passes, words = quiet_since(t, key, a)
            say("the alarm %s stands in ALARM; its metrics since its change: %s%s" % (key, words, ("; " + STAYS) if passes else ""))
            if passes:
                out[key] = words
    return out


def alarms_block(t: "Twin", by_data: bool = False, passed: Optional[Dict[str, str]] = None) -> Optional[str]:
    """Why the breaker is not armed: a breaker alarm that is missing, in ALARM, or has its actions disabled. `by_data`: an hour's alarm in
    ALARM is judged by the data since its change (passed_alarms()); `passed` then takes the reasons."""
    states = _alarm_states(t, breaker_alarm_keys(t))
    let = passed_alarms(t, states) if by_data else {}
    if passed is not None:
        passed.update(let)
    missing = sum(1 for a in states.values() if a is None)
    alarm = sum(1 for k, a in states.items() if a is not None and a.get("StateValue") == "ALARM" and k not in let)
    disabled = sum(1 for a in states.values() if a is not None and a.get("ActionsEnabled") is not True)
    if missing or alarm or disabled:
        return ("of %d breaker alarm(s), %d are not there, %d are in ALARM and %d have their actions disabled: an alarm acts only when it "
                "changes state, so under a standing ALARM the breaker is disarmed" % (len(states), missing, alarm, disabled))
    return None


# The two steps that are made by go-live and unmade by a trip: a rule that is disabled and a certificate that is INACTIVE
# are THERE, and "not found" was the word of a read that found them.
GO_LIVE = ("go-live-rule", "go-live-certificate")
NOT_LIVE = "not live (tripped, or not made live)"
AFTER_A_TRIP = ("After a trip of a twin that was live this is what the breaker left: `twinctl restore` (sdv/cloud/README.md) gives the three "
                "calls that make it live again, and their proofs")


def _pre_go_live(t: "Twin", r: Render) -> Optional[str]:
    block = alarms_block(t)
    if block:
        return block
    policy, thing, kind = _attached(t)
    if not policy or not thing or kind != "EXCLUSIVE_THING":
        tripped = any(t.state.status(step) in OURS for step in GO_LIVE)         # recorded as made live: the cut is then a trip's
        return ("the policy or the certificate is not attached as rendered (after an alarm's test the policy is attached again first)"
                + (". " + after_a_trip(t) if tripped else ""))
    named_gone(t)                                                   # no twin goes live on a breaker that names what is gone
    return None


def after_a_trip(t: "Twin") -> str:
    """AFTER_A_TRIP, and its second sentence when a fleet certificate is on record: restore attaches each set car's policy too."""
    on_record = any(t.state.status("fleet-certificate-%d" % k) in OURS for k in FLEET_CARS)
    return AFTER_A_TRIP + ("; and one call for each fleet car of the set, one more for a second policy it carries" if on_record else "")


def _b_live_rule(t: "Twin", r: Render) -> Built:
    n = t.n
    return Built([W("iot", "enable-topic-rule", "--rule-name", n.rule)], [("rule", R("iot", "get-topic-rule", "--rule-name", n.rule))],
                 [W("iot", "disable-topic-rule", "--rule-name", n.rule)])


def _j_live_rule(t: "Twin", r: Render, got: Dict[str, Any]) -> Tuple[bool, List[str]]:
    rule = _policy_of(got["rule"], "rule")
    return (rule is not None and rule.get("ruleDisabled") is False), []


def _b_live_certificate(t: "Twin", r: Render) -> Built:
    cert = r.lookup("CERT_ID", "go-live-certificate")
    reads = [] if "certificate" in r.provisional else [("certificate", R("iot", "describe-certificate", "--certificate-id", cert))]
    return Built([W("iot", "update-certificate", "--certificate-id", cert, "--new-status", "ACTIVE")], reads,
                 [W("iot", "update-certificate", "--certificate-id", cert, "--new-status", "INACTIVE")])


def _j_live_certificate(t: "Twin", r: Render, got: Dict[str, Any]) -> Tuple[bool, List[str]]:
    return _policy_of(got.get("certificate"), "certificateDescription", "status") == "ACTIVE", []


def _b_alarm_test(key: str) -> Callable[["Twin", Render], Built]:
    def build(t: "Twin", r: Render) -> Built:
        if key == "rule-count":
            r.lookup("RULE_COUNT_METRIC", "alarm-test-rule-count")
        return Built([W("cloudwatch", "set-alarm-state", "--alarm-name", t.n.alarm[key], "--state-value", "ALARM", "--state-reason",
                        "twinctl: a test of this alarm's action")])
    return build


def _b_reattach(t: "Twin", r: Render) -> Built:
    """The twin's policy attached again after the alarm tests, then each set car's own policy to its certificate."""
    return Built([W("iot", "attach-policy", "--policy-name", policy, "--target", str(r.lookup("FLEET_CERT_ARN_%d" % k if k else "CERT_ARN",
                                                                                              "reattach-policy")))
                  for k in [0] + fleet_set(t) for policy in car_policies(t, k)])


# --- The image transport: the ECR repositories (row B2) and the Orin's pull identity (rows B1 and B3)

def _operator_policy(t: "Twin", r: Render, obj: Any) -> Any:
    """THE OPERATOR ROLE'S POLICY WITH THE IMAGE TRANSPORT'S GRANTS, each part only with its key: templates/operator-role-policy-ecr.json
    with TWIN_ECR=1 (the reads with no resource type added to Any, ECR Public's writes named in Deny in
    place of ecr-public:*, the statement on the twin's repositories), templates/operator-role-policy-pull.json with TWIN_PULL_ROLE
    (the alias's listing added to Any, the statements on the alias and on the pull role). The new statements stand
    before the first Deny. With neither key the document is the template as it is, the one the owner made the role from.
    THE CODE UPDATE'S ACTION, lambda:UpdateFunctionCode, stands in the statement Function only while update_grant() says so, and the
    configuration update's, lambda:UpdateFunctionConfiguration, only while config_grant() does. erase-car's write is
    not here: it is a managed policy of its own (templates/operator-erase-policy.json)."""
    n = t.n
    if n.update_code:
        obj = _grant_update(obj)
    if n.update_config:
        obj = _grant_update(obj, CONFIG_ACTION)
    parts = ([r.fragment("operator-role-policy-ecr")] if n.ecr else []) + ([r.fragment("operator-role-policy-pull")] if n.pull_role else [])
    if not parts:
        return obj
    try:
        statements = obj["Statement"]
        by_sid = {s["Sid"]: s for s in statements}
        first_deny = [i for i, s in enumerate(statements) if s["Effect"] == "Deny"][0]
        added: List[Any] = []
        for part in parts:
            by_sid["Any"]["Action"] = list(by_sid["Any"]["Action"]) + list(part["Any"])
            if "Deny" in part:
                deny = list(by_sid["Deny"]["Action"])
                at = deny.index("ecr-public:*")
                by_sid["Deny"]["Action"] = deny[:at] + list(part["Deny"]) + deny[at + 1:]
            added += list(part["Statement"])
    except (KeyError, IndexError, ValueError, TypeError):
        refuse("template-invalid", "the operator policy's template, or one of the image transport's parts, is not in the form they are merged in")
    obj["Statement"] = statements[:first_deny] + added + statements[first_deny:]
    return obj


def c_images(repository: str) -> Call:
    return R("ecr", "list-images", "--repository-name", repository)


def c_image_by_tag(repository: str, tag: str) -> Call:
    return R("ecr", "describe-images", "--repository-name", repository, "--image-ids", "imageTag=" + tag)


def c_login_password() -> Call:
    """`push`'s login: what the CLI prints is the registry's password, which goes by a pipe into docker's stdin and into no file (the
    runner, which keeps every reply in the state directory, never sends this one: cmd_push spawns it)."""
    return R("ecr", "get-login-password")


def c_credential_endpoint() -> Call:
    return R("iot", "describe-endpoint", "--endpoint-type", "iot:CredentialProvider")


def ecr_repositories(n: "Names") -> List[str]:
    """Every repository of the twin's under its names: the app's, and the two release repositories while Names.ota holds."""
    return n.repositories + (n.ota_repositories if n.ota else [])


# The repositories of a step, by the names: the app's (ecr-repository, ecr-lifecycle) or the two release repositories
# (ota-repositories, ota-lifecycle).
# Each step's builders and judges are the same code over its own list, so the app's renders are as they are without the release repositories
Repos = Callable[[Names], List[str]]


def _app_repositories(n: "Names") -> List[str]:
    return n.repositories


def _ota_repositories(n: "Names") -> List[str]:
    return n.ota_repositories


def _b_repositories(of: Repos) -> Callable[["Twin", Render], Built]:
    def build(t: "Twin", r: Render) -> Built:
        """One repository per name, IMMUTABLE, encryption AES256 given explicitly, the twin's tag; no scanning configuration (it is the
        registry's) and NO REPOSITORY POLICY, ever (with none, only this account's principals reach it, through IAM)."""
        r.doc("repository-encryption")
        r.doc("repository-tags")
        creates, reads, deletes = [], [], []
        for repo in of(t.n):
            creates.append(W("ecr", "create-repository", "--repository-name", repo, "--image-tag-mutability", "IMMUTABLE",
                             "--encryption-configuration", r.url("repository-encryption"), "--tags", r.url("repository-tags")))
            reads += [("repository:" + repo, R("ecr", "describe-repositories", "--repository-names", repo)),
                      ("policy:" + repo, R("ecr", "get-repository-policy", "--repository-name", repo))]
            deletes.append(W("ecr", "delete-repository", "--repository-name", repo))
        return Built(creates, reads, deletes)
    return build


def _j_repositories(of: Repos) -> Callable[["Twin", Render, Dict[str, Any]], Tuple[bool, List[str]]]:
    def judge(t: "Twin", r: Render, got: Dict[str, Any]) -> Tuple[bool, List[str]]:
        found, diffs = [], []
        for repo in of(t.n):
            listed = [x for x in (got["repository:" + repo] or {}).get("repositories", []) or []
                      if isinstance(x, dict) and x.get("repositoryName") == repo]
            if not listed:
                continue
            found.append(repo)
            if listed[0].get("imageTagMutability") != "IMMUTABLE":
                diffs.append("%s: its tags are not IMMUTABLE" % repo)
            if _policy_of(listed[0], "encryptionConfiguration", "encryptionType") != "AES256":
                diffs.append("%s: its encryption is not AES256" % repo)
            if got["policy:" + repo] is not None:
                diffs.append("%s has a repository policy" % repo)
        if not found:
            return False, []
        return True, diffs + ["the repository %s is not there" % repo for repo in of(t.n) if repo not in found]
    return judge


def _ready_repositories(of: Repos) -> Callable[["Twin", Render], Optional[str]]:
    def ready(t: "Twin", r: Render) -> Optional[str]:
        for repo in of(t.n):
            images = (t.aws.read(c_images(repo)) or {}).get("imageIds", []) or []
            if images:
                return ("the repository %s holds %d image(s): they are deleted first, by hand (sdv/cloud/README.md, the ECR steps, says "
                        "how); the repository's delete takes no --force" % (repo, len(images)))
        return None
    return ready


def _lifecycle_doc(repo: str) -> str:
    """The lifecycle document of a repository: the release statements' own, the one rule by count for every other."""
    return "releases-lifecycle" if repo == RELEASES_REPOSITORY else "repository-lifecycle"


def _b_lifecycle(of: Repos) -> Callable[["Twin", Render], Built]:
    def build(t: "Twin", r: Render) -> Built:
        repos = of(t.n)
        for doc in sorted({_lifecycle_doc(repo) for repo in repos}):
            r.doc(doc)
        return Built([W("ecr", "put-lifecycle-policy", "--repository-name", repo, "--lifecycle-policy-text", r.url(_lifecycle_doc(repo)))
                      for repo in repos],
                     [("lifecycle:" + repo, R("ecr", "get-lifecycle-policy", "--repository-name", repo)) for repo in repos],
                     [W("ecr", "delete-lifecycle-policy", "--repository-name", repo) for repo in repos])
    return build


def _j_lifecycle(of: Repos) -> Callable[["Twin", Render, Dict[str, Any]], Tuple[bool, List[str]]]:
    def judge(t: "Twin", r: Render, got: Dict[str, Any]) -> Tuple[bool, List[str]]:
        present, diffs = False, []
        for repo in of(t.n):
            reply = got["lifecycle:" + repo]
            if reply is None:
                continue
            present = True
            try:
                text = json.loads(str(reply.get("lifecyclePolicyText")))
            except ValueError:
                text = None
            if not isinstance(text, dict) or not subset(r.obj(_lifecycle_doc(repo)), text):
                diffs.append("%s: its lifecycle policy is not the render" % repo)
        if present:
            diffs += ["%s has no lifecycle policy" % repo for repo in of(t.n) if got["lifecycle:" + repo] is None]
        return present, diffs
    return judge


_b_ecr_repository, _j_ecr_repository, _ready_ecr_repository = (_b_repositories(_app_repositories), _j_repositories(_app_repositories),
                                                                _ready_repositories(_app_repositories))
_b_ecr_lifecycle, _j_ecr_lifecycle = _b_lifecycle(_app_repositories), _j_lifecycle(_app_repositories)
_b_ota_repositories, _j_ota_repositories, _ready_ota_repositories = (_b_repositories(_ota_repositories), _j_repositories(_ota_repositories),
                                                                     _ready_repositories(_ota_repositories))
_b_ota_lifecycle, _j_ota_lifecycle = _b_lifecycle(_ota_repositories), _j_lifecycle(_ota_repositories)


def _pull_role_given(t: "Twin") -> str:
    if not t.n.pull_role:
        refuse("names-missing", "TWIN_PULL_ROLE is not given in the form twinctl takes for it: the pull steps that stand are not rendered")
    return t.n.pull_role


def _b_role_alias(t: "Twin", r: Render) -> Built:
    role = t.n.role_arn(_pull_role_given(t))
    return Built([W("iot", "create-role-alias", "--role-alias", ROLE_ALIAS, "--role-arn", role, "--credential-duration-seconds",
                    str(ROLE_ALIAS_SECONDS))],
                 [("alias", R("iot", "describe-role-alias", "--role-alias", ROLE_ALIAS))],
                 [W("iot", "delete-role-alias", "--role-alias", ROLE_ALIAS)])


def _j_role_alias(t: "Twin", r: Render, got: Dict[str, Any]) -> Tuple[bool, List[str]]:
    d = _policy_of(got["alias"], "roleAliasDescription")
    if d is None:
        return False, []
    diffs = []
    if d.get("roleArn") != t.n.role_arn(t.n.pull_role):
        diffs.append("it does not name the pull role")
    if d.get("credentialDurationSeconds") != ROLE_ALIAS_SECONDS or isinstance(d.get("credentialDurationSeconds"), bool):
        diffs.append("its credentials do not last %d s" % ROLE_ALIAS_SECONDS)
    return True, diffs


def _b_pull_policy(t: "Twin", r: Render) -> Built:
    n = t.n
    r.doc("pull-policy")
    r.doc("policy-tags")
    return Built([W("iot", "create-policy", "--policy-name", n.pull_policy, "--policy-document", r.url("pull-policy"), "--tags",
                    r.url("policy-tags"))],
                 [("policy", R("iot", "get-policy", "--policy-name", n.pull_policy))],
                 [W("iot", "delete-policy", "--policy-name", n.pull_policy)])


def _j_pull_policy(t: "Twin", r: Render, got: Dict[str, Any]) -> Tuple[bool, List[str]]:
    if got["policy"] is None:
        return False, []
    same = canon_policy(got["policy"].get("policyDocument")) == canon_policy(r.obj("pull-policy"))
    return True, ([] if same else ["its document is not the render"])


def _ready_pull_policy(t: "Twin", r: Render) -> Optional[str]:
    got = t.aws.read(R("iot", "list-targets-for-policy", "--policy-name", t.n.pull_policy))
    if got and got.get("targets"):
        return "the pull policy is still attached to %d target(s): it is detached first (teardown pull-attachment)" % len(got["targets"])
    return None


def _own_pull_cert(t: "Twin") -> Tuple[Optional[str], Optional[str]]:
    """The id the pull certificate's own step reads and deletes by, as _own_cert() is the twin's certificate's."""
    cert = t.state.fact(PULL_UNCONFIRMED) or t.state.fact("pull_certificate_id")
    return cert, (t.n.arn("iot", "cert/" + cert) if cert else None)


def _b_pull_certificate(t: "Twin", r: Render) -> Built:
    """The Orin's certificate for the credential provider, from the signing request made on the board (its key never
    leaves the board), created INACTIVE; `pull-active` and `pull-inactive` set it for a board day and after it."""
    n = t.n
    csr = r.input("TWIN_ORIN_CSR", "the Orin's signing request, made on the board where its key is made")
    if r.strict and "TWIN_ORIN_CERTIFICATE_OUT" not in n.v:
        refuse("input-unset", "TWIN_ORIN_CERTIFICATE_OUT is not set: where the pull certificate's PEM is written")
    out = Path(os.path.expanduser(n.v.get("TWIN_ORIN_CERTIFICATE_OUT", "twin_orin_certificate_out-is-not-set")))
    if r.strict and REDACT.in_a_work_tree(out):
        refuse("inside-a-work-tree", "the pull certificate's file would lie inside a work tree: it goes to the board's device directory")
    cert, _arn = _own_pull_cert(t)
    creates = [W("iot", "create-certificate-from-csr", "--certificate-signing-request", file_url(csr), "--no-set-as-active",
                 "--certificate-pem-outfile", out.as_posix())]
    if cert is None:
        return Built(creates, [], [])
    return Built(creates, [("certificate", R("iot", "describe-certificate", "--certificate-id", cert))],
                 [W("iot", "delete-certificate", "--certificate-id", cert)])


def _j_pull_certificate(t: "Twin", r: Render, got: Dict[str, Any]) -> Tuple[bool, List[str]]:
    d = _policy_of(got.get("certificate"), "certificateDescription")
    if d is None:
        return False, []
    return True, ([] if d.get("status") in ("ACTIVE", "INACTIVE") else ["it is neither ACTIVE nor INACTIVE"])


def _ready_pull_certificate(t: "Twin", r: Render) -> Optional[str]:
    cert, arn = _own_pull_cert(t)
    if cert is None or arn is None:
        return None
    d = _policy_of(t.aws.read(R("iot", "describe-certificate", "--certificate-id", cert)), "certificateDescription")
    if d is None:
        return None
    if d.get("status") != "INACTIVE":
        return "the pull certificate is not INACTIVE: it is set INACTIVE first (apply pull-inactive)"
    if (t.aws.read(R("iot", "list-attached-policies", "--target", arn)) or {}).get("policies"):
        return "a policy is still attached to the pull certificate: it is detached first (teardown pull-attachment)"
    if t.n.pull_thing:
        principals = t.aws.read(R("iot", "list-thing-principals-v2", "--thing-name", t.n.pull_thing)) or {}
        if any(p.get("principal") == arn for p in principals.get("thingPrincipalObjects", []) or []):
            return "the pull certificate is still attached to the pull thing: it is detached first (teardown pull-attachment)"
    if _policy_of(_function_read(t), "Environment", "Variables", PULL_VARIABLE) == arn:
        return ("the function's environment names the pull certificate, and a breaker that names what is gone fails its read-backs: with "
                "pull-attachment torn down, `twinctl update-config function` goes first")
    return None


def _pull_thing_given(t: "Twin") -> str:
    if not t.n.pull_thing:
        refuse("names-missing", "TWIN_PULL_THING is not given in the form twinctl takes for it, and the state records the pull thing")
    return t.n.pull_thing


def _b_pull_thing(t: "Twin", r: Render) -> Built:
    thing = _pull_thing_given(t)
    return Built([W("iot", "create-thing", "--thing-name", thing)], [("thing", R("iot", "describe-thing", "--thing-name", thing))],
                 [W("iot", "delete-thing", "--thing-name", thing)])


def _b_pull_attachment(t: "Twin", r: Render) -> Built:
    n = t.n
    arn = r.lookup("PULL_CERT_ARN", "pull-attachment")
    thing = _pull_thing_given(t) if (n.pull_thing or t.state.status("pull-thing") in OURS) else ""
    creates = [W("iot", "attach-policy", "--policy-name", n.pull_policy, "--target", arn)]
    deletes = [W("iot", "detach-policy", "--policy-name", n.pull_policy, "--target", arn)]
    reads = [] if "pull-certificate" in r.provisional else [("policies", R("iot", "list-attached-policies", "--target", arn))]
    if thing:
        creates.append(W("iot", "attach-thing-principal", "--thing-name", thing, "--principal", arn, "--thing-principal-type", "EXCLUSIVE_THING"))
        deletes.insert(0, W("iot", "detach-thing-principal", "--thing-name", thing, "--principal", arn))
        reads += [] if "pull-certificate" in r.provisional else [("principals", R("iot", "list-thing-principals-v2", "--thing-name", thing))]
    return Built(creates, reads, deletes)


def _j_pull_attachment(t: "Twin", r: Render, got: Dict[str, Any]) -> Tuple[bool, List[str]]:
    _cert_id, arn = _own_pull_cert(t)
    policy = any(p.get("policyName") == t.n.pull_policy for p in (got.get("policies") or {}).get("policies", []) or [])
    thing = "principals" in got
    mine = [p for p in (got.get("principals") or {}).get("thingPrincipalObjects", []) or [] if p.get("principal") == arn]
    if not policy and not mine:
        return False, []
    diffs = [] if policy else ["the pull policy is not attached to the pull certificate"]
    if thing and not mine:
        diffs.append("the pull certificate is not attached to the pull thing")
    elif thing and mine[0].get("thingPrincipalType") != "EXCLUSIVE_THING":
        diffs.append("the pull certificate's attachment to the pull thing is not exclusive")
    return True, diffs


def _b_pull_status(status: str) -> Callable[["Twin", Render], Built]:
    def build(t: "Twin", r: Render) -> Built:
        return Built([W("iot", "update-certificate", "--certificate-id", r.lookup("PULL_CERT_ID", "pull-" + status.lower()), "--new-status", status)])
    return build


def pull_certificates(t: "Twin") -> List[str]:
    """The pull certificate, while its step stands: the set `status` says apart from the twin's data certificate."""
    cert = t.state.fact("pull_certificate_id")
    return [cert] if cert and t.state.status("pull-certificate") in OURS else []


def breaker_pull(t: "Twin") -> Optional[str]:
    """THE PULL CERTIFICATE'S ARN IN THE BREAKER'S ENVIRONMENT, while its attachment stands (as a fleet car's): a target of its own,
    outside the cars' lists. `pulls` cuts it alone and every other trip cuts it too; the pull policy stays attached; `pull-active`
    alone brings it back, and no restore does."""
    cert = t.state.fact("pull_certificate_id")
    return t.n.arn("iot", "cert/" + cert) if cert and _live(t, "pull-attachment") else None


def car_policies(t: "Twin", car: int) -> List[str]:
    """What car `car`'s certificate carries (0 is the twin's own): its device policy, and the orders' shadow's while its step stands. The
    breaker detaches each, and a restore attaches each again."""
    return [t.n.fleet_policy(car) if car else t.n.policy] + ([t.n.wish_policy(car)] if _live(t, wish_steps(car)[0]) else [])


def _pull_covered(t: "Twin") -> Optional[str]:
    """Why a cut would not reach the pull certificate, or None: the function's environment and the breaker role, both AS READ."""
    arn = breaker_pull(t)
    if t.state.status("function") == "updating" or code_update_due(t.state):
        return "the function's update is due or not settled (`twinctl status`; `twinctl update-code function`)"
    if arn is None or _policy_of(_function_read(t), "Environment", "Variables", PULL_VARIABLE) != arn:
        return "the function's environment does not name the pull certificate: `twinctl update-config function` first"
    if not role_allows(t, [(a, arn) for a in ("iot:UpdateCertificate", "iot:DescribeCertificate")]):
        return "the breaker role, as read, does not allow the pull certificate: the owner makes it from its render, then `twinctl apply breaker-role`"
    return None


def pull_block(t: "Twin", passed: Optional[Dict[str, str]] = None) -> Optional[str]:
    """Why the pull certificate must not be ACTIVE: its alarm is not armed (in ALARM, unless the data since its change let it pass), or its
    cut does not reach it."""
    states = _alarm_states(t, PULL_ALARMS) if _live(t, "pull-alarm") else {"pulls": None}
    a = states["pulls"]
    if a is None:
        return "the alarm pulls is not there"
    if a.get("ActionsEnabled") is not True:
        return "the alarm pulls has its actions disabled"
    let = passed_alarms(t, states)
    if passed is not None:
        passed.update(let)
    if a.get("StateValue") == "ALARM" and not let:
        return "the alarm pulls is in ALARM: it acts only when it changes state, so it would cut nothing"
    return _pull_covered(t)


def _pre_pull_active(t: "Twin", r: Render) -> Optional[str]:
    """PULL-ACTIVE'S PRE, as fleet-active-k's: no pull certificate is ACTIVE unless its alarm is armed, the breaker names it, its role
    allows it and the pull cut's last run shows it INACTIVE."""
    passed: Dict[str, str] = {}
    block = pull_block(t, passed)
    if block:
        return block + ": the pull certificate is not made ACTIVE"
    if not pull_cut_shown(t.state_dir / "replies" / PULL_TRIP_PAYLOAD):
        return "the pull cut's record does not show the certificate INACTIVE: `twinctl apply pull-trip` first"
    note_passed(t, "pull-active", passed)
    return None


def _pre_pull_trip(t: "Twin", r: Render) -> Optional[str]:
    return _pull_covered(t)


def note_passed(t: "Twin", what: str, passed: Dict[str, str]) -> None:
    """The state's log of what went on over an alarm that stands in ALARM: which, why, and when."""
    if passed:
        t.state.data.setdefault("passed_alarms", []).append({"for": what, "alarms": dict(passed), "at": now()})
        t.state.save()


PULL_TRIP_PAYLOAD = "payload-pull-trip.json"


def pull_cut_shown(payload: Path) -> bool:
    """Whether the pull cut's record, in its form only, shows the pull certificate INACTIVE."""
    try:
        record = json.loads(payload.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(record, dict) and record.get("mode") == "pull-trip" and _policy_of(record, "pull", "state") == "INACTIVE"


# --- THE FLEET: cars B and C, each made as the twin's own thing, certificate, policy and
# attachments are, by its number k, and THE BREAKER'S SET: car A and every car whose attachments stand

FLEET_UNCONFIRMED = "fleet_certificate_id_%d_unconfirmed"


def fleet_set(t: "Twin") -> List[int]:
    """THE BREAKER'S SET beyond car A: car k while fleet-attachments-k stands. A certificate carries traffic only when
    ACTIVE with its policy attached, and the device policy is its only grant: so the attachment is the set's boundary, and a car
    can leave the set before its certificate is deleted."""
    return [k for k in FLEET_CARS if t.state.status("fleet-attachments-%d" % k) in OURS]


def _fleet_cert(t: "Twin", k: int) -> Tuple[Optional[str], Optional[str]]:
    cert = t.state.fact("fleet_certificate_id_%d" % k)
    return cert, (t.n.arn("iot", "cert/" + cert) if cert else None)


def _own_fleet_cert(t: "Twin", k: int) -> Tuple[Optional[str], Optional[str]]:
    """The id car k's certificate's own step reads and deletes by, as _own_cert() is the twin's certificate's."""
    cert = t.state.fact(FLEET_UNCONFIRMED % k) or t.state.fact("fleet_certificate_id_%d" % k)
    return cert, (t.n.arn("iot", "cert/" + cert) if cert else None)


def _environment_for(t: "Twin", r: Render, obj: Any, cars: Sequence[int]) -> Any:
    """THE FUNCTION'S ENVIRONMENT FOR THE SET: car A's certificate, client id and policies, then each set car's, in car
    order, one entry of policies per certificate (the breaker's pairs; a car's second policy joined by ":"), and the pull certificate
    in a variable of its own. With car A alone, one policy and no pull certificate, the template's render as it is."""
    v = obj["Variables"]
    certs = [v["TWIN_CERTIFICATE_ARNS"]] + [str(r.lookup("FLEET_CERT_ARN_%d" % k, "function-environment")) for k in cars]
    clients = [v["TWIN_CLIENT_IDS"]] + [t.n.fleet_thing(k) for k in cars]
    policies = [":".join(car_policies(t, k)) for k in [0] + list(cars)]
    pull = breaker_pull(t)
    obj["Variables"] = dict(v, TWIN_CERTIFICATE_ARNS=",".join(certs), TWIN_CLIENT_IDS=",".join(clients), TWIN_POLICY=",".join(policies),
                            **({PULL_VARIABLE: pull} if pull else {}))
    return obj


def _breaker_role_policy(t: "Twin", r: Render, obj: Any) -> Any:
    """THE BREAKER ROLE FOR THE SET: the statement Certificate names the set's certificates and the pull certificate, Connection the set's
    clients and PolicyTargets the set's policies; the actions are the template's. A statement with one resource keeps it as a string."""
    cars, pull = fleet_set(t), breaker_pull(t)
    policies = [t.n.arn("iot", "policy/" + p) for k in [0] + cars for p in car_policies(t, k)]
    try:
        by = {s["Sid"]: s for s in obj["Statement"]}
        more = {"Certificate": [str(r.lookup("FLEET_CERT_ARN_%d" % k, "breaker-role")) for k in cars] + ([pull] if pull else []),
                "Connection": [t.n.arn("iot", "client/" + t.n.fleet_thing(k)) for k in cars],
                "PolicyTargets": [p for p in policies if p != by["PolicyTargets"]["Resource"]]}
        for sid, added in more.items():
            if added:
                by[sid]["Resource"] = [by[sid]["Resource"]] + added
    except (KeyError, TypeError):
        refuse("template-invalid", "the breaker role's template has not the statements Certificate, Connection and PolicyTargets")
    return obj


def _b_fleet_thing(k: int) -> Callable[["Twin", Render], Built]:
    def build(t: "Twin", r: Render) -> Built:
        thing = t.n.fleet_thing(k)
        return Built([W("iot", "create-thing", "--thing-name", thing)], [("thing", R("iot", "describe-thing", "--thing-name", thing))],
                     [W("iot", "delete-thing", "--thing-name", thing)])
    return build


def _after_fleet_thing(k: int) -> Callable[["Twin", int, Any], None]:
    """What car k's thing's create records: a token of THIS making of the thing, which a run of fleet-active-k records beside its
    own (exit-checks: a car's "at least one vss key" stands on a run since its thing was made)."""
    def after(t: "Twin", index: int, reply: Any) -> None:
        t.state.record("fleet-thing-%d" % k, made=os.urandom(8).hex())
    return after


def _ready_fleet_thing(k: int) -> Callable[["Twin", Render], Optional[str]]:
    def ready(t: "Twin", r: Render) -> Optional[str]:
        listed = _shadows_listed(t, t.n.fleet_thing(k))
        if listed:
            return ("%d named shadow(s) are listed for car %d's thing: they are deleted and listed empty first (the step fleet-shadows-%d); "
                    "whether deleting the thing removes them is not known, and is not tried" % (len(listed), k, k))
        return None
    return ready


def _b_fleet_shadows(k: int) -> Callable[["Twin", Render], Built]:
    def build(t: "Twin", r: Render) -> Built:
        thing = t.n.fleet_thing(k)
        deletes = [W("iot-data", "delete-thing-shadow", "--thing-name", thing, "--shadow-name", s,
                     (t.state_dir / "replies" / ("shadow-deleted-car%d-%s.json" % (k, s))).as_posix()) for s in SHADOWS]
        return Built([], [("listed", R("iot-data", "list-named-shadows-for-thing", "--thing-name", thing))], deletes)
    return build


def _b_fleet_certificate(k: int) -> Callable[["Twin", Render], Built]:
    """Car k's certificate, from its signing request (made where its key is made: in WSL for a PC car, on the board for a
    board's), INACTIVE: as the twin's own."""
    def build(t: "Twin", r: Render) -> Built:
        n = t.n
        csr = r.input("TWIN_FLEET_CSR_%d" % k, "car %d's signing request, made where its key is made" % k)
        key = "TWIN_FLEET_CERTIFICATE_OUT_%d" % k
        if r.strict and key not in n.v:
            refuse("input-unset", "%s is not set: where car %d's certificate's PEM is written" % (key, k))
        out = Path(os.path.expanduser(n.v.get(key, key.lower() + "-is-not-set")))
        if r.strict and REDACT.in_a_work_tree(out):
            refuse("inside-a-work-tree", "car %d's certificate's file would lie inside a work tree: it goes to its device directory" % k)
        cert, _arn = _own_fleet_cert(t, k)
        creates = [W("iot", "create-certificate-from-csr", "--certificate-signing-request", file_url(csr), "--no-set-as-active",
                     "--certificate-pem-outfile", out.as_posix())]
        if cert is None:
            return Built(creates, [], [])
        return Built(creates, [("certificate", R("iot", "describe-certificate", "--certificate-id", cert))],
                     [W("iot", "delete-certificate", "--certificate-id", cert)])
    return build


def _ready_fleet_certificate(k: int) -> Callable[["Twin", Render], Optional[str]]:
    def ready(t: "Twin", r: Render) -> Optional[str]:
        cert, arn = _own_fleet_cert(t, k)
        if cert is None or arn is None:
            return None
        d = _policy_of(t.aws.read(R("iot", "describe-certificate", "--certificate-id", cert)), "certificateDescription")
        if d is None:
            return None
        if d.get("status") != "INACTIVE":
            return "car %d's certificate is not INACTIVE: it is set INACTIVE first (apply fleet-inactive-%d, or a trip)" % (k, k)
        if (t.aws.read(R("iot", "list-attached-policies", "--target", arn)) or {}).get("policies"):
            return "a policy is still attached to car %d's certificate: it is detached first (teardown fleet-attachments-%d)" % (k, k)
        principals = t.aws.read(R("iot", "list-thing-principals-v2", "--thing-name", t.n.fleet_thing(k))) or {}
        if any(p.get("principal") == arn for p in principals.get("thingPrincipalObjects", []) or []):
            return "car %d's certificate is still attached to its thing: it is detached first (teardown fleet-attachments-%d)" % (k, k)
        still_covered(t, "certificate", cert, k)
        return None
    return ready


def _b_fleet_policy(k: int) -> Callable[["Twin", Render], Built]:
    """`<prefix>-device-<k>`: templates/device-policy.json with car k's thing, held to topics.py's topics for that thing."""
    def build(t: "Twin", r: Render) -> Built:
        n = t.n
        thing, policy = n.fleet_thing(k), n.fleet_policy(k)
        r.context.update(THING=thing, CLIENT_ARN=n.arn("iot", "client/" + thing), POLICY=policy, POLICY_ARN=n.arn("iot", "policy/" + policy))
        r.put("device-policy", r.fragment("device-policy"), "fleet-device-policy-%d" % k)
        r.doc("policy-tags")
        return Built([W("iot", "create-policy", "--policy-name", policy, "--policy-document", r.url("device-policy"), "--tags",
                        r.url("policy-tags"))],
                     [("policy", R("iot", "get-policy", "--policy-name", policy))],
                     [W("iot", "delete-policy", "--policy-name", policy)])
    return build


def _ready_fleet_policy(k: int) -> Callable[["Twin", Render], Optional[str]]:
    def ready(t: "Twin", r: Render) -> Optional[str]:
        got = t.aws.read(R("iot", "list-targets-for-policy", "--policy-name", t.n.fleet_policy(k)))
        if got and got.get("targets"):
            return ("car %d's policy is still attached to %d target(s): it is detached first (teardown fleet-attachments-%d)"
                    % (k, len(got["targets"]), k))
        still_covered(t, "policy", t.n.fleet_policy(k), k)
        return None
    return ready


def _fleet_attached(t: "Twin", k: int) -> Tuple[bool, bool, str]:
    """(car k's policy is attached to its certificate, the certificate to its thing, the attachment's type)."""
    _cert_id, arn = _fleet_cert(t, k)
    if arn is None:
        return False, False, ""
    policies = t.aws.read(R("iot", "list-attached-policies", "--target", arn)) or {}
    principals = t.aws.read(R("iot", "list-thing-principals-v2", "--thing-name", t.n.fleet_thing(k))) or {}
    mine = [p for p in principals.get("thingPrincipalObjects", []) or [] if p.get("principal") == arn]
    return (any(p.get("policyName") == t.n.fleet_policy(k) for p in policies.get("policies", []) or []), bool(mine),
            str(mine[0].get("thingPrincipalType")) if mine else "")


def _b_fleet_attachments(k: int) -> Callable[["Twin", Render], Built]:
    def build(t: "Twin", r: Render) -> Built:
        n = t.n
        arn = str(r.lookup("FLEET_CERT_ARN_%d" % k, "fleet-attachments-%d" % k))
        thing, policy = n.fleet_thing(k), n.fleet_policy(k)
        reads = [] if ("fleet-certificate-%d" % k) in r.provisional else [
            ("policies", R("iot", "list-attached-policies", "--target", arn)),
            ("principals", R("iot", "list-thing-principals-v2", "--thing-name", thing))]
        return Built([W("iot", "attach-policy", "--policy-name", policy, "--target", arn),
                      W("iot", "attach-thing-principal", "--thing-name", thing, "--principal", arn, "--thing-principal-type", "EXCLUSIVE_THING")],
                     reads,
                     [W("iot", "detach-thing-principal", "--thing-name", thing, "--principal", arn),
                      W("iot", "detach-policy", "--policy-name", policy, "--target", arn)])
    return build


def _j_fleet_attachments(k: int) -> Judge:
    def judge(t: "Twin", r: Render, got: Dict[str, Any]) -> Tuple[bool, List[str]]:
        _cert_id, arn = _fleet_cert(t, k)
        policy = any(p.get("policyName") == t.n.fleet_policy(k) for p in (got.get("policies") or {}).get("policies", []) or [])
        mine = [p for p in (got.get("principals") or {}).get("thingPrincipalObjects", []) or [] if p.get("principal") == arn]
        if not policy and not mine:
            return False, []
        diffs = [] if policy else ["the policy is not attached to the certificate (tripped, or half made)"]
        if not mine:
            diffs.append("the certificate is not attached to the thing")
        elif mine[0].get("thingPrincipalType") != "EXCLUSIVE_THING":
            diffs.append("the certificate's attachment to the thing is not exclusive")
        return True, diffs
    return judge


def _pre_fleet_attachments(k: int) -> Callable[["Twin", Render], Optional[str]]:
    def pre(t: "Twin", r: Render) -> Optional[str]:
        if t.state.status("fleet-attachments-%d" % k) not in OURS:   # a step that stands, read again, changes no set
            set_change(t, k, join=True)
        return None
    return pre


def _ready_fleet_attachments(k: int) -> Callable[["Twin", Render], Optional[str]]:
    def ready(t: "Twin", r: Render) -> Optional[str]:
        cert, _arn = _fleet_cert(t, k)
        d = _policy_of(t.aws.read(R("iot", "describe-certificate", "--certificate-id", cert)), "certificateDescription") if cert else None
        if d is not None and d.get("status") != "INACTIVE":
            return "car %d's certificate is not INACTIVE: it is set INACTIVE first (apply fleet-inactive-%d, or a trip)" % (k, k)
        set_change(t, k, join=False)
        return None
    return ready


def _b_fleet_status(k: int, status: str) -> Callable[["Twin", Render], Built]:
    def build(t: "Twin", r: Render) -> Built:
        return Built([W("iot", "update-certificate", "--certificate-id", str(r.lookup("FLEET_CERT_ID_%d" % k, "fleet-certificate-%d" % k)),
                        "--new-status", status)])
    return build


def _after_fleet_active(k: int) -> Callable[["Twin", int, Any], None]:
    """A run of fleet-active-k records which making of car k's thing it ran on (_after_fleet_thing())."""
    def after(t: "Twin", index: int, reply: Any) -> None:
        made = t.state.data["steps"].get("fleet-thing-%d" % k, {}).get("made")
        t.state.record("fleet-active-%d" % k, ran_on=made if isinstance(made, str) else "")
    return after


def code_update_due(state: State) -> bool:
    """update_grant()'s "due": the function stands on another zip than the one `build-breaker` would write from the source as it
    stands. A source that cannot be built makes none due."""
    entry = state.data["steps"].get("function", {})
    inputs = entry.get("inputs")
    recorded = inputs.get("TWIN_BREAKER_ZIP") if isinstance(inputs, dict) else None
    if entry.get("status") not in OURS or not isinstance(recorded, str):
        return False
    try:
        return source_build() != recorded
    except TwinError:
        return False


def _function_read(t: "Twin") -> Optional[Dict[str, Any]]:
    """The function's configuration as read, or None when it is not found."""
    got = _policy_of(t.aws.read(R("lambda", "get-function", "--function-name", t.n.function)), "Configuration")
    return got if isinstance(got, dict) else None


def _listed_names(value: Any) -> List[str]:
    return [x.strip() for x in str(value or "").split(",") if x.strip()]


def _pairs(variables: Any) -> Any:
    """TWIN_POLICY in its form, beside TWIN_CERTIFICATE_ARNS (breaker.py's pairs): one name; or one per certificate, as the set of
    (certificate, its policy) pairs, so that a pair crossed differs although the two lists hold the same names; or neither."""
    v = variables if isinstance(variables, dict) else {}
    certs = _listed_names(v.get("TWIN_CERTIFICATE_ARNS"))
    policies = [x.strip() for x in str(v.get("TWIN_POLICY") or "").split(",")]
    if len(policies) == 1:
        return ("one", policies[0])
    if len(policies) != len(certs):
        return ("count", len(policies), len(certs))
    return ("pairs", sorted(zip(certs, policies)))


def set_environment(t: "Twin", cars: Sequence[int]) -> Dict[str, Any]:
    """The function's environment as rendered for car A and `cars`."""
    r = Render(t, "function", strict=False)
    return dict(r.doc("function-environment", edit=lambda obj: _environment_for(t, r, obj, list(cars)))["Variables"])


def active_fleet_certificates(t: "Twin") -> List[int]:
    """The cars whose certificate the state records as made and reads ACTIVE, each read first (`describe-certificate` by its id)."""
    out = []
    for k in FLEET_CARS:
        cert, _arn = _own_fleet_cert(t, k)
        if cert is None or t.state.status("fleet-certificate-%d" % k) not in OURS:
            continue
        d = _policy_of(t.aws.read(R("iot", "describe-certificate", "--certificate-id", cert)), "certificateDescription")
        if d is not None and d.get("status") == "ACTIVE":
            out.append(k)
    return out


def twin_read_cut(t: "Twin") -> bool:
    """THE TWIN READ AS CUT: the rule disabled and every certificate the function's environment names
    INACTIVE, each READ, never taken from the state. A certificate that is not found carries no traffic, and counts as cut."""
    rule = _policy_of(t.aws.read(R("iot", "get-topic-rule", "--rule-name", t.n.rule)), "rule")
    if not isinstance(rule, dict) or rule.get("ruleDisabled") is not True:
        return False
    fn = _function_read(t)
    for entry in _listed_names(_policy_of(fn, "Environment", "Variables", "TWIN_CERTIFICATE_ARNS")):
        cert = re.fullmatch(r"arn:aws:iot:[a-z0-9-]+:[0-9]+:cert/([0-9a-f]{64})", entry)
        if cert is None:
            return False
        d = _policy_of(t.aws.read(R("iot", "describe-certificate", "--certificate-id", cert.group(1))), "certificateDescription")
        if d is not None and d.get("status") != "INACTIVE":
            return False
    return True


STILL_UPDATING = ("the function's update is on record and not settled: `twinctl status`, `twinctl update-code function` or `twinctl update-config "
                  "function` reads the function and settles the record first; nothing was sent")
CODE_FIRST = ("a code update is due (the function stands on another zip than the source's build): `twinctl update-code function` carries "
              "the new code first, on the function as it stands; nothing was sent")


def set_change(t: "Twin", k: int, join: bool) -> None:
    """A SET CHANGE, car k's attachments made (`join`) or torn down, refused before any write, each by its name:
    while a fleet certificate the state records as made reads ACTIVE (fleet-active-standing: the certificate would stay ACTIVE on a
    breaker configuration no dry trip cut; `fleet-inactive-j` is the way out); while a code update is due (code-first), except THE
    CHANGE BACK, after which the set's environment render is the function's environment as read, except A LEAVE TOWARD IT, after
    which the function's environment as read is the render for a part of the set, and except a teardown on a twin read as
    cut; while the function's update is unsettled (still-updating)."""
    active = active_fleet_certificates(t)
    if active:
        refuse("fleet-active-standing", "%d fleet certificate(s) read ACTIVE (car %s): the breaker's set does not change while one is, since "
               "it would stay ACTIVE on a configuration no dry trip cut. `twinctl apply fleet-inactive-%d` first; nothing was sent"
               % (len(active), ", ".join(str(j) for j in active), active[0]))
    if code_update_due(t.state):
        after = sorted(set(fleet_set(t)) | {k}) if join else [j for j in fleet_set(t) if j != k]
        read = _policy_of(_function_read(t), "Environment", "Variables")
        # A LEAVE goes also when the function names a part of the set after it: it moves the set toward what the function names, and
        # changes nothing the breaker acts on (with both cars joined before update-config, car C's leaving; car B's is then the change
        # back, and update-code has its way). A join goes only as the change back itself
        toward = [after] if join else [[j for i, j in enumerate(after) if part >> i & 1] for part in range(1 << len(after))]
        back = any(read == set_environment(t, cars) for cars in toward)
        if not back and not (not join and twin_read_cut(t)):
            refuse("code-first", CODE_FIRST + ". The breaker's set changes after it (only a change back to the set the function names, "
                   "or a leave toward it, goes before it)")
    if t.state.status("function") == "updating":
        refuse("still-updating", STILL_UPDATING)


def take_back_set(t: "Twin", step_id: str, why: str) -> None:
    """A CAR JOINS OR LEAVES THE SET: every record that stood on the set is taken back, as take_back() does for a step
    made anew: the breaker role's `verified`, and through it function-status, the dry trip, every alarm test, reattach-policy and
    every fleet-active-j's `done`."""
    taken = ["breaker-role"] if t.state.status("breaker-role") == "verified" else []
    taken += [s.id for s in dependents(t, "breaker-role") if t.state.status(s.id) in ("done", "verified")]
    for sid in taken:
        t.state.record(sid, status=STALE, stale_for=step_id)
    say("%s %s: the breaker's set changed, and %d record(s) stood on it and are taken back (%s): each is applied again before a step "
        "that needs it, the breaker role read again once the owner made it from its render, and `twinctl update-config function` "
        "gives the function the set's time-out and environment." % (why, step_id, len(taken), ", ".join(taken) or "none"))


def still_covered(t: "Twin", what: str, value: str, k: int) -> None:
    """fleet-still-covered: car k's policy or certificate is not torn down while the function's environment,
    as read, names it (TWIN_POLICY the policy, TWIN_CERTIFICATE_ARNS the certificate), unless the twin is read as cut."""
    variables = _policy_of(_function_read(t), "Environment", "Variables") or {}
    if what == "policy":
        named = any(value in entry.split(":") for entry in _listed_names(variables.get("TWIN_POLICY")))
    else:
        named = any(value in entry for entry in _listed_names(variables.get("TWIN_CERTIFICATE_ARNS")))
    if named and not twin_read_cut(t):
        refuse("fleet-still-covered", "the function's environment, as read, names car %d's %s: a breaker whose environment names what is gone "
               "fails its read-backs. A car's leaving runs `twinctl update-config function` first; on a twin read as cut (a trip) it "
               "goes without; nothing was sent" % (k, what))


def named_gone(t: "Twin") -> None:
    """fleet-named-gone: the function's environment, as read, names a certificate or a policy beyond car A's that is not
    found. On a twin read as cut a fleet certificate and policy can be torn down while the environment names them; this keeps that
    twin from going live on a breaker that would fail every read-back. With the one-car environment it never fires."""
    variables = _policy_of(_function_read(t), "Environment", "Variables") or {}
    own = t.state.fact("certificate_id")
    for entry in _listed_names(variables.get("TWIN_CERTIFICATE_ARNS")):
        cert = re.fullmatch(r"arn:aws:iot:[a-z0-9-]+:[0-9]+:cert/([0-9a-f]{64})", entry)
        if (own and own in entry) or cert is None:
            continue
        if t.aws.read(R("iot", "describe-certificate", "--certificate-id", cert.group(1))) is None:
            refuse("fleet-named-gone", "the function's environment names a certificate that is not found: the breaker would fail every "
                   "read-back. `twinctl update-config function` on the set as it stands, or the whole teardown, first")
    for entry in _listed_names(variables.get("TWIN_POLICY")):
        policy = entry.split(":")[0]                                # a further one that is gone holds nobody: the function takes it as detached
        if policy != t.n.policy and t.aws.read(R("iot", "get-policy", "--policy-name", policy)) is None:
            refuse("fleet-named-gone", "the function's environment names a policy that is not found: the breaker would fail its listing of "
                   "that policy's targets. `twinctl update-config function` on the set as it stands, or the whole teardown, first")


def role_allows_set(t: "Twin", cars: Sequence[int]) -> bool:
    """Whether the breaker role, AS READ, allows every certificate, client and policy ARN of the set as rendered, and the pull
    certificate's, each in an Allow statement that holds the actions the role's render gives that resource."""
    n, pull = t.n, breaker_pull(t)
    certs = [str(Render(t, "breaker-role", strict=False).lookup("CERT_ARN", "breaker-role"))]
    certs += [n.arn("iot", "cert/" + str(_fleet_cert(t, k)[0])) for k in cars] + ([pull] if pull else [])
    need = [(a, c) for c in certs for a in ("iot:UpdateCertificate", "iot:DetachPolicy", "iot:DescribeCertificate")]
    need += [("iot:DeleteConnection", n.arn("iot", "client/" + thing)) for thing in [n.thing] + [n.fleet_thing(k) for k in cars]]
    need += [("iot:ListTargetsForPolicy", n.arn("iot", "policy/" + policy)) for k in [0] + list(cars) for policy in car_policies(t, k)]
    return role_allows(t, need)


def role_allows(t: "Twin", need: Sequence[Tuple[str, str]]) -> bool:
    """Whether the breaker role's inline policy, as read and never by its record, allows each (action, resource) of `need`."""
    name = t.n.breaker_role
    got = _policy_of(t.aws.read(R("iam", "get-role-policy", "--role-name", name, "--policy-name", t.n.role_policy_name(name))), "PolicyDocument")
    try:
        doc = json.loads(got) if isinstance(got, str) else got
        statements = [s for s in _listed(doc["Statement"]) if isinstance(s, dict) and s.get("Effect") == "Allow"]
    except (ValueError, KeyError, TypeError):
        return False
    return all(any(action in [str(x) for x in _listed(s.get("Action"))] and resource in [str(x) for x in _listed(s.get("Resource"))]
                   for s in statements) for action, resource in need)


DRY_TRIP_PAYLOAD = "payload-dry-trip.json"


def _pre_fleet_active(k: int) -> Callable[["Twin", Render], Optional[str]]:
    """FLEET-ACTIVE-K'S PRE (the cost rule held in code): no fleet certificate is ACTIVE unless the function's environment, its
    role and a dry trip cover it. Each check read before the call, each refused by its own name, nothing sent. `status`'s proof for a
    set car's ACTIVE certificate holds the same records again (the alarms, the function, function-status, the role, the dry trip)."""
    def pre(t: "Twin", r: Render) -> Optional[str]:
        passed: Dict[str, str] = {}
        block = alarms_block(t, by_data=True, passed=passed)
        if block:
            refuse("breaker-not-armed", block + ": car %d's certificate is not made ACTIVE" % k)
        policy, thing, kind = _fleet_attached(t, k)
        if not policy or not thing or kind != "EXCLUSIVE_THING":
            refuse("fleet-not-attached", "car %d's policy is not attached to its certificate, or the certificate not to its thing exclusively "
                   "(after an alarm's test the policies are attached again first: reattach-policy)" % k)
        if t.state.status("function") == "updating":
            refuse("still-updating", STILL_UPDATING)
        if code_update_due(t.state):
            refuse("code-first", CODE_FIRST + ": a rebuilt zip is not passed over")
        present, diffs = observe(t, t.render(t.step("function"), strict=False))
        if not present or diffs:
            refuse("function-not-the-sets", "the function as read is not its render for the set (%s): its environment and time-out are the "
                   "set's after `twinctl update-config function`, its code the recorded zip" % ("; ".join(diffs) or "not found"))
        present, diffs = observe(t, t.render(t.step("breaker-role"), strict=False))
        if not present or diffs:
            refuse("breaker-role-not-rendered", "the breaker role as read is not its render for the set: the owner makes it from its render, "
                   "then `twinctl apply breaker-role`")
        if t.state.status("function-status") != "done":
            # `status`'s proof holds it, and a set change or an update takes it back with the dry trip
            refuse("function-status-not-done", "function-status's last run is not `done` (a set change or an update of the function took it "
                   "back): `twinctl apply function-status` reads the function again first")
        cars = [0] + fleet_set(t)
        policies = sum(len(car_policies(t, j)) for j in cars)
        if t.state.status("dry-trip") != "done" or not dry_trip_covers(t.state_dir / "replies" / DRY_TRIP_PAYLOAD, len(cars), policies):
            refuse("dry-trip-not-covering", "the dry trip's last run is not `done`, or its record does not show the cut of the whole set (cut, "
                   "and as many certificates, client ids and policies as the set has): `twinctl apply dry-trip` on the set first")
        note_passed(t, "fleet-active-%d" % k, passed)
        return None
    return pre


def dry_trip_covers(payload: Path, size: int, policies: int) -> bool:
    """Whether the dry trip's record, read in its form only (as trip_facts() reads it), shows the cut of a set of `size` cars with
    `policies` policies: `cut` true, counts.certificates and counts.client_ids `size`, counts.policies `policies` (the one-name form
    reads a fleet as cut while each car's own policy stays attached, and its record has no counts.policies)."""
    try:
        record = json.loads(payload.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    counts = record.get("counts") if isinstance(record, dict) else None
    if not isinstance(counts, dict) or record.get("mode") != "trip" or record.get("cut") is not True:
        return False
    want = {"certificates": size, "client_ids": size, "policies": policies}
    return all(counts.get(key) == n and not isinstance(counts.get(key), bool) for key, n in want.items())


def fleet_table(t: "Twin", k: int) -> List[Step]:
    """Car k's seven steps."""
    car = "car %s (%d)" % ("BC"[k - 2], k)
    return [
        Step("fleet-thing-%d" % k, "F%d" % k, "%s: its thing (TWIN_FLEET_THING_%d)" % (car, k), _b_fleet_thing(k), _j_thing, listing="things",
             ready=_ready_fleet_thing(k), after=_after_fleet_thing(k)),
        Step("fleet-shadows-%d" % k, "F%d" % k, "%s: its two named shadows (no create call; approved with fleet-active-%d)" % (car, k),
             _b_fleet_shadows(k), _j_shadows, kind="appears", needs=("fleet-thing-%d" % k,), base="fleet-thing-%d" % k),
        Step("fleet-certificate-%d" % k, "F%d" % k, "%s: its certificate, from its signing request, INACTIVE" % car, _b_fleet_certificate(k),
             _j_pull_certificate, listing="certificates", ready=_ready_fleet_certificate(k),
             after=_after_cert("fleet_certificate_id_%d" % k, FLEET_UNCONFIRMED % k, "fleet-certificate-%d" % k)),
        Step("fleet-policy-%d" % k, "F%d" % k, "%s: its device policy" % car, _b_fleet_policy(k), _j_policy, listing="policies",
             ready=_ready_fleet_policy(k)),
        Step("fleet-attachments-%d" % k, "F%d" % k, "%s: its two attachments; the car joins the breaker's set" % car, _b_fleet_attachments(k),
             _j_fleet_attachments(k), needs=("fleet-thing-%d" % k, "fleet-certificate-%d" % k, "fleet-policy-%d" % k),
             pre=_pre_fleet_attachments(k), ready=_ready_fleet_attachments(k), changes_set=True),
        Step("fleet-active-%d" % k, "F%d" % k, "%s: its certificate ACTIVE, for a fleet session (by its own printed hash each time)" % car,
             _b_fleet_status(k, "ACTIVE"), None, kind="action", needs=("fleet-attachments-%d" % k, "reattach-policy"), pre=_pre_fleet_active(k),
             after=_after_fleet_active(k)),
        Step("fleet-inactive-%d" % k, "F%d" % k, "%s: its certificate INACTIVE, after the session" % car, _b_fleet_status(k, "INACTIVE"), None,
             kind="action", needs=("fleet-certificate-%d" % k,)),
    ]


# --- the orders' shadow: a named shadow the device may only read, and the policy that lets it

def _wish_thing(t: "Twin", car: int) -> str:
    return t.n.fleet_thing(car) if car else t.n.thing


def _b_wish_policy(car: int) -> Callable[["Twin", Render], Built]:
    def build(t: "Twin", r: Render) -> Built:
        policy = t.n.wish_policy(car)
        r.context.update(THING=_wish_thing(t, car))
        r.put("device-wish-policy", r.fragment("device-wish-policy"), "device-wish-policy-%d" % car)
        r.doc("policy-tags")
        arn = str(r.lookup("FLEET_CERT_ARN_%d" % car if car else "CERT_ARN", wish_steps(car)[0]))
        reads = [("policy", R("iot", "get-policy", "--policy-name", policy))]
        if not r.provisional:
            reads.append(("policies", R("iot", "list-attached-policies", "--target", arn)))
        return Built([W("iot", "create-policy", "--policy-name", policy, "--policy-document", r.url("device-wish-policy"), "--tags",
                        r.url("policy-tags")), W("iot", "attach-policy", "--policy-name", policy, "--target", arn)], reads,
                     [W("iot", "detach-policy", "--policy-name", policy, "--target", arn), W("iot", "delete-policy", "--policy-name", policy)])
    return build


def _j_wish_policy(car: int) -> Judge:
    def judge(t: "Twin", r: Render, got: Dict[str, Any]) -> Tuple[bool, List[str]]:
        attached = any(p.get("policyName") == t.n.wish_policy(car) for p in (got.get("policies") or {}).get("policies", []) or [])
        if got["policy"] is None:
            return False, []
        diffs = []
        if canon_policy(got["policy"].get("policyDocument")) != canon_policy(r.obj("device-wish-policy")):
            diffs.append("its document is not the render")
        if not attached:
            diffs.append("it is not attached to the car's certificate")
        return True, diffs
    return judge


def _b_wish_shadow(car: int) -> Callable[["Twin", Render], Built]:
    def build(t: "Twin", r: Render) -> Built:
        thing, label = _wish_thing(t, car), "wish-car%d" % car if car else "wish"
        r.doc("wish-shadow")
        replies = t.state_dir / "replies"
        return Built([W("iot-data", "update-thing-shadow", "--thing-name", thing, "--shadow-name", WISH_SHADOW, "--cli-binary-format",
                        "raw-in-base64-out", "--payload", r.url("wish-shadow"), (replies / ("shadow-written-%s.json" % label)).as_posix())],
                     [("listed", R("iot-data", "list-named-shadows-for-thing", "--thing-name", thing))],
                     [W("iot-data", "delete-thing-shadow", "--thing-name", thing, "--shadow-name", WISH_SHADOW,
                        (replies / ("shadow-deleted-%s.json" % label)).as_posix())])
    return build


def _j_wish_shadow(t: "Twin", r: Render, got: Dict[str, Any]) -> Tuple[bool, List[str]]:
    return WISH_SHADOW in ((got["listed"] or {}).get("results", []) or []), []


def wish_table(car: int) -> List[Step]:
    """The two steps of one car, the policy first: a connector reads the shadow only once it is attached."""
    policy, shadow = wish_steps(car)
    who, tail = ("car %s (%d)" % ("BC"[car - 2], car), "-%d" % car) if car else ("the twin's thing", "")
    made = "fleet-" if car else ""
    return [
        Step(policy, "W%s" % (car or ""), "%s: the right to read the orders' shadow, a second policy on its certificate" % who,
             _b_wish_policy(car), _j_wish_policy(car), needs=(made + "thing" + tail, made + "certificate" + tail, made + "attachments" + tail),
             listing="policies", changes_set=True),
        Step(shadow, "W%s" % (car or ""), "%s: the orders' shadow; cockpit-desired and select write it from here on, and only a connector "
             "with SDV_TWIN_ORDERS=wish reads it" % who, _b_wish_shadow(car), _j_wish_shadow, needs=(made + "thing" + tail, policy)),
    ]


def orders_shadow(t: "Twin", car: Optional[int]) -> str:
    """The named shadow the operator's orders for one car go to: `wish` while its wish-shadow step stands as made and proven,
    `config` when it was never made or is torn down. Anything between is refused: an order goes where the car's connector looks."""
    step = wish_steps(car or 0)[1]
    status = t.state.status(step)
    if status in ("absent", "deleted"):
        return "config"
    if status != "created":
        refuse("orders-shadow-unsettled", "the step %s is on record as %s: which shadow holds this car's orders is not settled; its apply "
               "or its teardown is finished first; nothing was printed or sent" % (step, status))
    return WISH_SHADOW


# --- the twin-only budget, the operator role's managed policy of reads, and spend's reads

def c_budget_attachments(t: "Twin") -> Call:
    return R("iam", "list-attached-role-policies", "--role-name", t.n.operator_role)


def c_budget_policy(t: "Twin") -> Call:
    return R("iam", "get-policy", "--policy-arn", t.n.budget_policy_arn)


def c_budget_policy_version(t: "Twin", version: str) -> Call:
    """The document of the version get-policy names as the default: a value only that reply gives (plan's stand-in: SAMPLE_VERSION)."""
    return R("iam", "get-policy-version", "--policy-arn", t.n.budget_policy_arn, "--version-id", version)


def _budgets(op: str, t: "Twin", *args: str) -> Call:
    """A read of the twin's budget. Budgets is one global endpoint: the CLI's endpoint rules (2.35.1) send a call of any region of the
    partition there, signed for us-east-1, so the --region is not needed; it is given all the same (GLOBAL_REGION), and every call
    names the account (--account-id), which a read-back never prints."""
    return R("budgets", op, "--account-id", t.n.account, "--budget-name", t.n.budget_name, *args, "--region", GLOBAL_REGION)


def _number(value: Any) -> str:
    return "%g" % float(value)


def notification_words(alert: Dict[str, Any]) -> str:
    """An alert as the CLI's shorthand takes it for --notification (the form of its own example of
    describe-subscribers-for-notification)."""
    return "NotificationType=%s,ComparisonOperator=%s,Threshold=%s,ThresholdType=%s" % (
        alert["NotificationType"], alert["ComparisonOperator"], _number(alert["Threshold"]), alert.get("ThresholdType", "PERCENTAGE"))


def c_budget(t: "Twin") -> Call:
    return _budgets("describe-budget", t)


def c_budget_notifications(t: "Twin") -> Call:
    return _budgets("describe-notifications-for-budget", t)


def c_budget_subscribers(t: "Twin", alert: Dict[str, Any]) -> Call:
    return _budgets("describe-subscribers-for-notification", t, "--notification", notification_words(alert))


def c_create_budget(t: "Twin", r: Render) -> Call:
    """THE OWNER'S ONE CALL BY HAND, under the owner's own identity: never sent by twinctl, which holds no Budgets write.
    It is written into <state>/budget-by-hand.txt, and its argv is in the hash `apply budget` prints."""
    return W("budgets", "create-budget", "--account-id", t.n.account, "--budget", r.url("budget"), "--notifications-with-subscribers",
             r.url("budget-notifications"), "--region", GLOBAL_REGION)


def c_cost(t: "Twin", start: str, end: str) -> Call:
    """spend's one Cost Explorer read: [start, end) by day, UnblendedCost, under the twin's tag, by service. The filter is
    Cost Explorer's own Expression, its tag key without `user:` (the form of the CLI's own example's group-by on a tag; INFERRED for
    a filter). Cost Explorer's endpoint rules send any region of the partition to us-east-1, as Budgets'; --region is given too."""
    return R("ce", "get-cost-and-usage", "--time-period", "Start=%s,End=%s" % (start, end), "--granularity", "MONTHLY", "--metrics", COST_METRIC,
             "--group-by", "Type=DIMENSION,Key=SERVICE",
             "--filter", json.dumps({"Tags": {"Key": TAG_KEY, "Values": [t.n.prefix]}}, sort_keys=True, separators=(",", ":")),
             "--region", GLOBAL_REGION)


class _Denied(Exception):
    """A budget step's read that the service answered as not allowed (Aws.read_or_denied()): said in its place, never a value."""


def read_allowed(t: "Twin", call: Call, label: str) -> Any:
    reply, denied = t.aws.read_or_denied(call, label)
    if denied:
        raise _Denied()
    return reply


def _decoded(document: Any) -> Any:
    """A managed policy's document as get-policy-version answers it: the API's is URL-encoded (RFC 3986, the IAM model's documentation)
    and the CLI decodes it (from memory of botocore's IAM handler); either is taken."""
    if not isinstance(document, str):
        return document
    for text in (document, urllib.parse.unquote(document)):
        try:
            return json.loads(text)
        except ValueError:
            continue
    return None


def _b_budget_policy(t: "Twin", r: Render) -> Built:
    r.doc("operator-budget-policy")
    return Built(reads=[("attached", c_budget_attachments(t)), ("policy", c_budget_policy(t))])


def _j_budget_policy(t: "Twin", r: Render, got: Dict[str, Any]) -> Tuple[bool, List[str]]:
    """Present when get-policy finds it. As rendered when its default version's document is the render AND the operator role's
    attached managed policies are this one alone: a managed policy attached by hand, of any width, is otherwise invisible to the
    role's own check (its trust and inline policies). Another attachment is named by its count, never by its ARN."""
    policy = _policy_of(got["policy"], "Policy")
    if not isinstance(policy, dict):
        return False, []
    diffs = []
    version = policy.get("DefaultVersionId")
    document = None
    if isinstance(version, str) and re.fullmatch(r"v[1-9][0-9]*(\.[A-Za-z0-9-]*)?", version):
        document = _policy_of(read_allowed(t, c_budget_policy_version(t, version), r.step), "PolicyVersion", "Document")
    if canon_policy(_decoded(document)) != canon_policy(r.obj("operator-budget-policy")):
        diffs.append("document")
    attached = [str(p.get("PolicyArn")) for p in (_policy_of(got["attached"], "AttachedPolicies") or []) if isinstance(p, dict)]
    known = (t.n.budget_policy_arn,) + ((t.n.erase_policy_arn,) if t.n.erase else ())        # erase-car's, while its key is given
    others = len([a for a in attached if a not in known])
    if t.n.budget_policy_arn not in attached:
        diffs.append("attachments (this policy is not attached to the operator role)")
    if others:
        diffs.append("attachments (%d other managed polic%s attached to the operator role)" % (others, "y" if others == 1 else "ies"))
    return True, diffs


def _b_budget(t: "Twin", r: Render) -> Built:
    r.doc("budget")
    alerts = r.doc("budget-notifications")
    return Built(reads=[("budget", c_budget(t)), ("notifications", c_budget_notifications(t))]
                 + [("subscribers:" + _number(a["Notification"]["Threshold"]), c_budget_subscribers(t, a["Notification"])) for a in alerts])


def _same_amount(got: Any, want: str) -> bool:
    return isinstance(got, str) and bool(DECIMAL_TEXT.fullmatch(got)) and decimal.Decimal(got) == decimal.Decimal(want)


def budget_fields(r: Render, budget: Any) -> List[str]:
    """The fields of the budget's own description that are not the render's, by name, in a fixed order; never a value."""
    want = r.obj("budget")
    b: Dict[str, Any] = budget if isinstance(budget, dict) else {}
    types: Dict[str, Any] = b["CostTypes"] if isinstance(b.get("CostTypes"), dict) else {}
    filters: Dict[str, Any] = b["CostFilters"] if isinstance(b.get("CostFilters"), dict) else {}
    checks = [
        ("name", b.get("BudgetName") == want["BudgetName"]),
        ("limit", _same_amount(_policy_of(b, "BudgetLimit", "Amount"), want["BudgetLimit"]["Amount"])),
        ("unit", _policy_of(b, "BudgetLimit", "Unit") == want["BudgetLimit"]["Unit"]),
        ("time unit", b.get("TimeUnit") == want["TimeUnit"]),
        ("type", b.get("BudgetType") == want["BudgetType"]),
        ("filter", {k: sorted(str(x) for x in _listed(v)) for k, v in filters.items()} == {k: sorted(v) for k, v in want["CostFilters"].items()}),
        ("cost types", all(types.get(k, default) is want["CostTypes"].get(k, default) for k, default in COST_TYPE_DEFAULTS.items())),
    ]
    return [field for field, ok in checks if not ok]


def _same_alert(got: Any, want: Dict[str, Any]) -> bool:
    if not isinstance(got, dict):
        return False
    try:
        threshold = float(got["Threshold"]) == float(want["Threshold"])
    except (KeyError, TypeError, ValueError):
        return False
    return (threshold and got.get("NotificationType") == want["NotificationType"] and got.get("ComparisonOperator") == want["ComparisonOperator"]
            and got.get("ThresholdType", "PERCENTAGE") == want["ThresholdType"])


def _j_budget(t: "Twin", r: Render, got: Dict[str, Any]) -> Tuple[bool, List[str]]:
    """Present when describe-budget finds it. Every field rendered is held: the budget's own (budget_fields()), each alert, and each
    alert's subscriber, the one e-mail address; an alert the render does not hold (a forecast among them) is a difference too."""
    if got["budget"] is None:
        return False, []
    diffs = budget_fields(r, _policy_of(got["budget"], "Budget"))
    alerts = [a["Notification"] for a in r.obj("budget-notifications")]
    listed = _policy_of(got["notifications"], "Notifications") or []
    listed = listed if isinstance(listed, list) else []
    for alert in alerts:
        at = _number(alert["Threshold"])
        if not any(_same_alert(x, alert) for x in listed):
            diffs.append("alert %s %%" % at)
            continue
        subscribers = _policy_of(got["subscribers:" + at], "Subscribers")
        if not isinstance(subscribers, list) or [(s.get("SubscriptionType"), s.get("Address")) for s in subscribers if isinstance(s, dict)] != [
                ("EMAIL", t.n.v.get("TWIN_NOTICE_ADDRESS"))] or len(subscribers) != 1:
            diffs.append("subscriber of alert %s %%" % at)
    if [x for x in listed if not any(_same_alert(x, a) for a in alerts)]:
        diffs.append("alerts")
    return True, diffs


def budget_table(t: "Twin") -> List[Step]:
    """The twin-only budget's two steps, after the operator role's (table()): the owner's, never created or deleted here."""
    return [
        Step("operator-budget-policy", "E3", "the operator role's managed policy (its name: the role's and -budget-read), reads only: the "
             "owner makes it from this render and attaches it to the operator role", _b_budget_policy, _j_budget_policy, kind="owner"),
        Step("budget", "E3", "the twin-only monthly cost budget (its name: the prefix's and -twin) and its three alerts: the owner makes it "
             "from this render, by the line of budget-by-hand.txt; held by its hash", _b_budget, _j_budget, kind="owner",
             needs=("operator-budget-policy",)),
    ]


def e3_observe(t: "Twin", rd: "Rendered") -> Tuple[bool, List[str]]:
    """A budget step's reads and its judge, each read through read_allowed(): a denied read raises _Denied, said in its place."""
    got = {key: read_allowed(t, call, rd.step.id) for key, call in rd.built.reads}
    assert rd.step.judge is not None
    return rd.step.judge(t, rd.render, got)


def e3_words(t: "Twin", rd: "Rendered") -> str:
    """What `status` says of a budget step: state words only, never an amount."""
    try:
        present, diffs = e3_observe(t, rd)
    except _Denied:
        return "not read (denied)"
    if not present:
        return "not found"
    return "differs (%s)" % ", ".join(diffs) if diffs else "read, as rendered"


LISTINGS: Dict[str, Tuple[Call, Callable[[Any], List[str]]]] = {
    "buckets": (R("s3api", "list-buckets"), lambda o: [str(b.get("Name")) for b in o.get("Buckets", []) or []]),
    "log-groups": (R("logs", "describe-log-groups"), lambda o: [str(g.get("logGroupName")) for g in o.get("logGroups", []) or []]),
    "streams": (R("firehose", "list-delivery-streams"), lambda o: [str(s) for s in o.get("DeliveryStreamNames", []) or []]),
    "rules": (R("iot", "list-topic-rules"), lambda o: [str(r.get("ruleName")) for r in o.get("rules", []) or []]),
    "things": (R("iot", "list-things"), lambda o: [str(x.get("thingName")) for x in o.get("things", []) or []]),
    "certificates": (R("iot", "list-certificates"), lambda o: [str(c.get("certificateId")) for c in o.get("certificates", []) or []]),
    "policies": (R("iot", "list-policies"), lambda o: [str(p.get("policyName")) for p in o.get("policies", []) or []]),
    "databases": (R("glue", "get-databases"), lambda o: [str(d.get("Name")) for d in o.get("DatabaseList", []) or []]),
    "workgroups": (R("athena", "list-work-groups"), lambda o: [str(w.get("Name")) for w in o.get("WorkGroups", []) or []]),
    "functions": (R("lambda", "list-functions"), lambda o: [str(f.get("FunctionName")) for f in o.get("Functions", []) or []]),
    "topics": (R("sns", "list-topics"), lambda o: [str(x.get("TopicArn")) for x in o.get("Topics", []) or []]),
    "alarms": (R("cloudwatch", "describe-alarms"), lambda o: [str(a.get("AlarmName")) for a in o.get("MetricAlarms", []) or []]),
}
# The image transport's two listings, in a table only when a step of theirs is (listings_of()): a baseline taken without the image
# transport holds neither, so each holds the twin's own namespace only, which nothing else made is in (a name in it the baseline lacks is a
# leftover of the twin's, or a name taken by someone else, which `apply` refuses as not ours by the step's own read).
LISTINGS_PHASE6: Dict[str, Tuple[Call, Callable[[Any], List[str]]]] = {
    "repositories": (R("ecr", "describe-repositories"),
                     lambda o: [str(x.get("repositoryName")) for x in o.get("repositories", []) or []
                                if isinstance(x, dict) and str(x.get("repositoryName", "")).startswith(ECR_NAMESPACE + "/")]),
    "role-aliases": (R("iot", "list-role-aliases"), lambda o: [str(a) for a in o.get("roleAliases", []) or [] if str(a).startswith(ECR_NAMESPACE)]),
}


def listing_of(key: str) -> Tuple[Call, Callable[[Any], List[str]]]:
    return LISTINGS[key] if key in LISTINGS else LISTINGS_PHASE6[key]


def listings_of(t: "Twin") -> Dict[str, Tuple[Call, Callable[[Any], List[str]]]]:
    """LISTINGS, and the image transport's of the steps the table holds: with no new key it is LISTINGS, as it was."""
    out = dict(LISTINGS)
    out.update({s.listing: LISTINGS_PHASE6[s.listing] for s in t.steps if s.listing in LISTINGS_PHASE6})
    return out


# --- the calls a command sends that are no step's own: each has one constructor, used where it is sent and in OTHER

def c_identity() -> Call:
    return R("sts", "get-caller-identity")


def c_endpoint() -> Call:
    return R("iot", "describe-endpoint", "--endpoint-type", "iot:Data-ATS")


def c_tagged(t: "Twin") -> Call:
    return R("resourcegroupstaggingapi", "get-resources", "--tag-filters", "Key=%s,Values=%s" % (t.n.tag_key, t.n.prefix))


def c_objects(t: "Twin", top: bool = False) -> Call:
    return R("s3api", "list-objects-v2", "--bucket", t.n.bucket, *(("--delimiter", "/") if top else ()))


def c_delete_objects(t: "Twin", url: str) -> Call:
    return W("s3api", "delete-objects", "--bucket", t.n.bucket, "--delete", url)


def c_policy_targets(t: "Twin") -> Call:
    return R("iot", "list-targets-for-policy", "--policy-name", t.n.policy)


def c_account_block(t: "Twin", region: Optional[str] = None) -> Call:
    return R("s3control", "get-public-access-block", "--account-id", t.n.account, *(("--region", region) if region else ()))


def c_shadow_read(t: "Twin", shadow: str, car: int = 0) -> Call:
    """A named shadow's read: the twin's thing's, or car `car`'s, each into a reply file of its own."""
    thing, label = (t.n.thing, "") if not car else (t.n.fleet_thing(car), "car%d-" % car)
    return R("iot-data", "get-thing-shadow", "--thing-name", thing, "--shadow-name", shadow,
             (t.state_dir / "replies" / ("shadow-read-%s%s.json" % (label, shadow))).as_posix())


C_SECURITY_GROUPS = R("ec2", "describe-security-groups")
C_AUTHORIZERS = R("iot", "list-authorizers")
C_DOMAINS = R("iot", "list-domain-configurations")
C_POOLS = R("cognito-identity", "list-identity-pools", "--max-results", "60")
C_REST_APIS = R("apigateway", "get-rest-apis")
C_HTTP_APIS = R("apigatewayv2", "get-apis")


def stop_calls(rule: str, thing: str, policy: str, cert: str, arn: str) -> List[Call]:
    """The manual stop: the trip's four calls, for when the function is broken. By the five values they are made of and not by
    a Names: the file a stop writes first is made of whatever the names file and the state give (hand_text())."""
    return [W("iot", "disable-topic-rule", "--rule-name", rule),
            W("iot", "update-certificate", "--certificate-id", cert, "--new-status", "INACTIVE"),
            W("iot-data", "delete-connection", "--client-id", thing),
            W("iot", "detach-policy", "--policy-name", policy, "--target", arn)]


def fleet_stop_calls(thing: str, policy: str, cert: str, arn: str) -> List[Call]:
    """The manual stop's three calls for a fleet car, after the twin's four: its certificate INACTIVE, its
    connection deleted, its own policy detached. The rule is the twin's, disabled by the first of the four."""
    return [W("iot", "update-certificate", "--certificate-id", cert, "--new-status", "INACTIVE"),
            W("iot-data", "delete-connection", "--client-id", thing),
            W("iot", "detach-policy", "--policy-name", policy, "--target", arn)]


def restore_calls(n: Names, cert: str, arn: str, further: Sequence[str] = ()) -> Tuple[List[Call], List[Call]]:
    """By hand after a trip: the three reverse calls the owner runs, and the read that proves each; the certificate's further policies
    (the orders' shadow's) are attached right after its first."""
    attach = [W("iot", "attach-policy", "--policy-name", policy, "--target", arn) for policy in [n.policy] + list(further)]
    # the rule before the certificate, as go-live goes: a car that is back publishes into a rule that stores it
    return (attach + [W("iot", "enable-topic-rule", "--rule-name", n.rule),
                      W("iot", "update-certificate", "--certificate-id", cert, "--new-status", "ACTIVE")],
            [R("iot", "list-attached-policies", "--target", arn) for _a in attach]
            + [R("iot", "get-topic-rule", "--rule-name", n.rule), R("iot", "describe-certificate", "--certificate-id", cert)])


def rule_replace(rule: str, url: str) -> List[Call]:
    """A rule's whole payload in place of the one it has (the API reference, ReplaceTopicRule: every parameter is given)."""
    return [W("iot", "replace-topic-rule", "--rule-name", rule, "--topic-rule-payload", url)]


def policy_new(policy: str, url: str) -> List[Call]:
    """A policy's new text as its default version, which is the operative one of every certificate that carries it."""
    return [W("iot", "create-policy-version", "--policy-name", policy, "--policy-document", url, "--set-as-default")]


def policy_back(policy: str, old: str, new: str) -> List[Call]:
    return [W("iot", "set-default-policy-version", "--policy-name", policy, "--policy-version-id", old),
            W("iot", "delete-policy-version", "--policy-name", policy, "--policy-version-id", new)]


def policy_done(policy: str, old: str) -> List[Call]:
    return [W("iot", "delete-policy-version", "--policy-name", policy, "--policy-version-id", old)]


def _this() -> Any:
    """What this file defines, as car_data.py is given it."""
    return types.SimpleNamespace(**globals())


def _b_other(t: "Twin", r: Render) -> Built:
    """THE CALLS OUTSIDE THE TABLE: what a command sends, or writes out for the owner to run, that is no step's own.
    One list, so that `plan` gives these to the CLI and holds the operator role's policy to them as to the table's,
    and so that a test can hold that no command sends a call which is in neither. The delete of the bucket's objects
    stands here with a sample key; the real one names what is listed at that moment."""
    n = t.n
    cert, arn = str(r.lookup("CERT_ID", "other")), str(r.lookup("CERT_ARN", "other"))
    r.put("delete-objects", {"Objects": [{"Key": "telemetry/a-key-that-stands-for-what-is-listed"}], "Quiet": True})
    restore, proofs = restore_calls(n, cert, arn, car_policies(t, 0)[1:])
    # The certificate's own delete and the read of the thing's principals stand in the table only once the state holds the
    # certificate's id; here they stand with the placeholder, so that `plan` gives them to the CLI and holds the operator
    # role's policy to them also from the state the owner makes that role from.
    r.doc("device-policy")
    r.doc("rule-payload")
    # `update-policy`'s, with sample version ids: what a reply gives; and `update-rule`'s
    versions = (rule_replace(n.rule, r.url("rule-payload")) + policy_new(n.policy, r.url("device-policy")) + policy_back(n.policy, "1", "2")
                + policy_done(n.policy, "1"))
    writes = ([_invoke(t, r, "invoke-trip", "trip"), c_delete_objects(t, r.url("delete-objects"))] + versions
              + stop_calls(n.rule, n.thing, n.policy, cert, arn) + restore + [W("iot", "delete-certificate", "--certificate-id", cert)])
    # the account's Block Public Access is read twice, the second time through GLOBAL_REGION: never the twin's own region
    # (names-region-not-taken), so it is always a second read
    reads = [c_identity(), c_endpoint(), c_tagged(t), c_objects(t), c_objects(t, top=True), c_policy_targets(t), c_account_block(t),
             c_account_block(t, GLOBAL_REGION)]
    day = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
    r.put("alarm-data-sample", [{"Id": "m1", "MetricStat": {"Metric": {"Namespace": "AWS/IoT", "MetricName": "PublishIn.Success", "Dimensions": []},
                                                            "Period": 60, "Stat": "Sum"}, "ReturnData": True}])
    reads += [c_metric_data(r.url("alarm-data-sample"), day, day + datetime.timedelta(hours=1))]      # alarm_data()'s, with a sample hour
    reads += [C_SECURITY_GROUPS, C_AUTHORIZERS, C_DOMAINS, C_POOLS, C_REST_APIS, C_HTTP_APIS] + [c_shadow_read(t, s) for s in SHADOWS]
    reads += [R("iot", "list-thing-principals-v2", "--thing-name", n.thing)]
    if not n.rehearsal:                                              # export-car's and erase-car's, with a sample key
        sample = "telemetry/a-key-that-stands-for-what-is-listed"
        reads += [CAR_DATA.c_get_object(_this(), t, sample, t.state_dir / "car-work" / "object")]
        writes += [CAR_DATA.c_shadow_delete(_this(), t, n.thing, "", s) for s in SHADOWS + (WISH_SHADOW,)]
        reads += [] if n.wish else [c_shadow_read(t, WISH_SHADOW)]
        if n.erase:
            writes += [CAR_DATA.c_put_object(_this(), t, sample, t.state_dir / "car-work" / "body")]
    if n.ecr:
        # The image transport: `push`'s login and its read-back (with a sample tag), the repositories' image listings a teardown reads first,
        # and exit-checks' registry reads, ECR Public's through us-east-1
        reads += [c_login_password(), c_image_by_tag(n.repositories[0], "0.0.0-arm64")]
        if n.ota:
            reads += [c_image_by_tag(RELEASES_REPOSITORY, STATEMENT_TAGS["release"] % 1)]        # a statement's, with a sample tag
        reads += [c_images(repo) for repo in ecr_repositories(n)]
        reads += [R("ecr", "get-registry-policy"), R("ecr", "describe-registry"), R("ecr", "describe-pull-through-cache-rules"),
                  R("ecr", "get-registry-scanning-configuration"), R("ecr-public", "describe-repositories", "--region", GLOBAL_REGION)]
    if n.pull_role:
        reads += [c_credential_endpoint()]                         # `ecr-config`'s one read
    for k in [j for j in t.fleet_cars if j in n.fleet]:
        # the stop's three calls of each car, restore's attach and its proof, and the car's shadow reads (exit-checks)
        car_cert, car_arn = str(r.lookup("FLEET_CERT_ID_%d" % k, "other")), str(r.lookup("FLEET_CERT_ARN_%d" % k, "other"))
        writes += fleet_stop_calls(n.fleet_thing(k), n.fleet_policy(k), car_cert, car_arn)
        writes += [W("iot", "attach-policy", "--policy-name", policy, "--target", car_arn) for policy in car_policies(t, k)]
        reads += [R("iot", "list-attached-policies", "--target", car_arn)] + [c_shadow_read(t, s, k) for s in SHADOWS]
        writes += [CAR_DATA.c_shadow_delete(_this(), t, n.fleet_thing(k), "car%d-" % k, s) for s in SHADOWS + (WISH_SHADOW,)]
        reads += [] if n.wish else [c_shadow_read(t, WISH_SHADOW, k)]
    if n.wish:
        reads += [c_shadow_read(t, WISH_SHADOW, k) for k in [0] + [j for j in t.fleet_cars if j in n.fleet]]          # exit-checks
    if "budget" in t.by_id:
        # spend's reads (its describe-budget, and Cost Explorer's with a sample month), and the managed policy's own document with
        # a sample version id: a value only get-policy's reply gives. Only with the switch, so that no render moves without it
        reads += [c_budget(t), c_cost(t, *SAMPLE_PERIOD), c_budget_policy_version(t, SAMPLE_VERSION)]
    reads += proofs + [call for _key, (call, _names) in sorted(listings_of(t).items())]
    return Built(writes, [("other-%d" % i, call) for i, call in enumerate(reads)], [])


OTHER = Step("other", "-", "the calls a command sends that are no step's own", _b_other, None, kind="other")


def table(t: "Twin") -> List[Step]:
    """THE STEP TABLE, in the order of the resource table. `teardown` is this list read backwards."""
    n = t.n
    notice = ["notice-topic"] if n.notice else []
    steps = [
        _role_step("operator-role", "A1.3", "the twin operator role (the owner makes it from this render)", lambda n: n.operator_role,
                   policy=_operator_policy),
        _role_step("rule-role", "A1.4", "the rule's role (the owner makes it)", lambda n: n.rule_role),
        _role_step("firehose-role", "A1.4", "the Firehose role (the owner makes it)", lambda n: n.firehose_role),
        _role_step("iot-logging-role", "A1.4", "the IoT logging role (the owner makes it)", lambda n: n.iot_logging_role),
        Step("bucket", "1", "the bucket", _b_bucket, _j_bucket, rehearse=True, listing="buckets", ready=_ready_bucket),
        Step("bucket-objects", "1", "emptying the bucket (teardown only; permanent)", lambda t, r: Built(), None, kind="empty", rehearse=True),
        _log_group_step("firehose-log", "2", "Firehose's error log group and its stream", lambda n: n.firehose_log_group,
                        lambda n: n.firehose_log_stream, rehearse=True),
        Step("stream", "3", "the Firehose stream", _b_stream, _j_stream, needs=("bucket", "firehose-log", "firehose-role"), listing="streams"),
        Step("rule", "4", "the topic rule, created disabled", _b_rule, _j_rule, needs=("stream", "rule-role"), listing="rules"),
        Step("thing", "5", "the thing", _b_thing, _j_thing, rehearse=True, listing="things", ready=_ready_thing),
        Step("shadows", "5", "the two named shadows (no create call; approved with go-live)", _b_shadows, _j_shadows, kind="appears",
             needs=("thing",), rehearse=True),
        Step("certificate", "6", "the certificate, from the device's CSR, INACTIVE", _b_certificate, _j_certificate, rehearse=True,
             listing="certificates", ready=_ready_certificate, after=_after_certificate),
        Step("policy", "7", "the device policy", _b_policy, _j_policy, rehearse=True, listing="policies", ready=_ready_policy),
        Step("attachments", "8", "the two attachments", _b_attachments, _j_attachments, needs=("thing", "certificate", "policy"),
             rehearse=True),
        Step("glue", "9", "the Glue database and table", _b_glue, _j_glue, needs=("bucket",), rehearse=True, listing="databases"),
        Step("workgroup", "10", "the Athena workgroup", _b_workgroup, _j_workgroup, needs=("bucket",), rehearse=True, listing="workgroups"),
        _log_group_step("breaker-log", "11", "the breaker's log group", lambda n: n.breaker_log_group),
        _role_step("breaker-role", "12", "the breaker's role (the owner makes it, once the certificate exists)", lambda n: n.breaker_role,
                   needs=("certificate",), policy=_breaker_role_policy),
        Step("function", "13", "the breaker function", _b_function, _j_function,
             needs=("breaker-role", "breaker-log", "rule", "policy", "certificate", "thing"), listing="functions"),
        Step("function-concurrency", "13", "the function's reserved concurrency of 1", _b_concurrency, _j_concurrency, needs=("function",)),
        Step("function-status", "13", "one invoke with the status payload: reads only",
             lambda t, r: Built([_invoke(t, r, "invoke-status", "function-status")]), None, kind="action", needs=("function",)),
        Step("function-policy", "14", "the function's resource policy: one statement per breaker alarm", _b_function_policy,
             _j_function_policy, needs=("function",)),
    ]
    # The budget's two steps: right after the operator role's step, so that a teardown reaches them last (it deletes neither). With
    # the key, and, as the ECR and pull steps are, whatever the names file says once the state records one of them (the key is
    # bound then: BUDGET_BOUND)
    if not n.rehearsal and n.budget:
        steps[1:1] = budget_table(t)
    if n.notice or n.rehearsal:
        steps.append(Step("notice-topic", "15", "the notice topic, its policy and the owner's e-mail subscription (the owner confirms it)",
                          _b_topic, _j_topic, rehearse=True, listing="topics"))
    steps.append(_alarm_step("alarms", "16", "the five breaker alarms", "alarms", ["function", "function-policy", "stream", "rule"] + notice,
                             rehearse=True))
    if n.notice:
        steps.append(_alarm_step("alarm-notice", "16", "the notice alarm on the function's Errors", "alarm-notice", ["function"] + notice))
    # IoT's log group has the service's own fixed name, and the service makes it itself once logging was ever on in the
    # region: then it is there before the twin, and `apply` refuses it as not ours. The owner's
    # choice: delete it by hand first (its events go with it), or keep it and set TWIN_IOT_LOG_GROUP_ADOPT=1. Adopted, it is
    # a step of the owner's kind: read and held to the render (the owner sets its retention), never created and never
    # deleted here. The switch does not reach a group the state records as MADE here: that one stays the driver's to delete.
    adopt = n.v.get("TWIN_IOT_LOG_GROUP_ADOPT", "0") == "1" and not n.rehearsal and t.state.status("iot-log-group") not in OURS
    steps += [
        _log_group_step("iot-log-group", "17", "IoT's log group, which was there before the twin (adopted: read, never created or deleted)"
                        if adopt else "IoT's log group", lambda n: n.iot_log_group, adopted=adopt),
        Step("iot-logging", "17", "IoT logging at ERROR (a region-wide setting)", _b_iot_logging, _j_iot_logging,
             needs=("iot-log-group", "iot-logging-role")),
        Step("dry-trip", "17a", "the dry trip: the function's writes under its real role, before anything is live",
             lambda t, r: Built([_invoke(t, r, "invoke-trip", "dry-trip")]), None, kind="action", needs=("function", "attachments", "rule")),
    ]
    # before the dry trip: the last resource before go-live, so that a half-made one on a live twin is torn down past go-live alone
    steps.insert(-1, _math_alarm_step("cost-alarms", "17", "the alarms on what is metered under none of the five: rejected publishes and "
                                      "gets, connects and subscribes; with their statements in the function's policy", COST_ALARMS,
                                      "alarms-cost", "function-policy-cost", ["function", "function-policy", "alarms"] + notice))
    for key in COST_ALARMS:
        steps.append(Step("alarm-test-" + key, "17b", "the alarm %s set to ALARM once: its action invokes the function" % key,
                          _b_alarm_test(key), None, kind="action", needs=("cost-alarms", "dry-trip")))
    for key in BREAKER_ALARMS:
        steps.append(Step("alarm-test-" + key, "17b", "the alarm %s set to ALARM once: its action invokes the function" % key,
                          _b_alarm_test(key), None, kind="action", needs=("alarms", "function-policy", "dry-trip")))
    steps += [
        Step("reattach-policy", "17b", "the policy attached again after the tests", _b_reattach, None, kind="action",
             needs=["attachments"] + ["alarm-test-" + k for k in BREAKER_ALARMS + COST_ALARMS]),
        Step("go-live-rule", "18", "go-live: the rule enabled", _b_live_rule, _j_live_rule, kind="resource",
             needs=["rule", "alarms", "cost-alarms", "iot-logging", "reattach-policy"] + (["alarm-notice"] if n.notice else []),
             pre=_pre_go_live),
        Step("go-live-certificate", "18", "go-live: the certificate ACTIVE", _b_live_certificate, _j_live_certificate,
             needs=("go-live-rule",), pre=_pre_go_live),
    ]
    # Row 19 waits for the account's first readings: until then it is no step. Once its alarm is recorded as made it stays one whatever the
    # names file says: with the three keys taken out again, `teardown`, `status` and `verify-gone` would otherwise not know
    # the step. Its render then refuses by the missing key's name until the keys are back.
    if any(k in n.v for k in ROW_19_KEYS) or (not n.rehearsal and t.state.status("rule-count-alarm") in OURS):
        steps += [
            _alarm_step("rule-count-alarm", "19", "the rule-side count's alarm, with its statement in the function's policy",
                        "alarm-rule-count", ["alarms", "go-live-certificate"], extra=True),
            Step("alarm-test-rule-count", "19", "the rule-side alarm set to ALARM once", _b_alarm_test("rule-count"), None, kind="action",
                 needs=("rule-count-alarm",)),
        ]
    # THE IMAGE TRANSPORT: after every step of the twin's, so that a teardown removes them first. In the table with their key,
    # and, as row 19's, whatever the names file says once the state records one of them as made (a pull step as made or read).
    if not n.rehearsal and (n.ecr or any(t.state.status(s) in OURS for s in ECR_STEPS)):
        steps += [
            Step("ecr-repository", "B2", "the ECR repositories, one per app: tags IMMUTABLE, AES256, the twin's tag, no repository policy",
                 _b_ecr_repository, _j_ecr_repository, listing="repositories", ready=_ready_ecr_repository),
            Step("ecr-lifecycle", "B2", "each repository's lifecycle: one rule, the newest %d images kept" % LIFECYCLE_KEEP, _b_ecr_lifecycle,
                 _j_ecr_lifecycle, needs=("ecr-repository",)),
        ]
    if not n.rehearsal and n.ota:
        steps += [
            # Steps of their own, so that the app's repository and its lifecycle keep the renders they were made from; after
            # them, so that a teardown removes these first. With their key or while one stands (Names.ota)
            Step("ota-repositories", "-", "the OTA repositories sdv-twin/releases and sdv-twin/pi5-payload: tags IMMUTABLE, AES256, "
                 "the twin's tag, no repository policy", _b_ota_repositories, _j_ota_repositories, listing="repositories",
                 ready=_ready_ota_repositories),
            Step("ota-lifecycle", "-", "each OTA repository's lifecycle: the newest %d payloads and the newest %d test statements kept, "
                 "every release statement kept" % (LIFECYCLE_KEEP, LIFECYCLE_KEEP),
                 _b_ota_lifecycle, _j_ota_lifecycle, needs=("ota-repositories",)),
        ]
    if n.pulls:
        thing = bool(n.pull_thing) or t.state.status("pull-thing") in OURS
        steps += [
            _role_step("pull-role", "B1", "the ECR pull role the credential provider assumes (the owner makes it from this render)",
                       lambda n: n.pull_role, key="TWIN_PULL_ROLE"),
            Step("role-alias", "B3", "the role alias %s: the pull role, %d s" % (ROLE_ALIAS, ROLE_ALIAS_SECONDS), _b_role_alias, _j_role_alias,
                 needs=("pull-role",), listing="role-aliases"),
            Step("pull-policy", "B3", "the pull certificate's IoT policy: iot:AssumeRoleWithCertificate on the role alias, nothing else",
                 _b_pull_policy, _j_pull_policy, listing="policies", ready=_ready_pull_policy),
        ]
        if thing:                                                   # before the certificate, as the twin's thing (row 5) is before its own
            steps.append(Step("pull-thing", "B3", "the thing the pull certificate is attached to (TWIN_PULL_THING)", _b_pull_thing, _j_thing,
                              listing="things"))
        steps += [
            Step("pull-certificate", "B3", "the Orin's pull certificate, from its signing request, INACTIVE", _b_pull_certificate,
                 _j_pull_certificate, listing="certificates", ready=_ready_pull_certificate, after=_after_pull_certificate),
            Step("pull-attachment", "B3",
                 "the pull policy attached to the pull certificate%s" % (", the certificate to the pull thing" if thing else ""),
                 _b_pull_attachment, _j_pull_attachment, needs=("pull-certificate", "pull-policy") + (("pull-thing",) if thing else ()),
                 changes_set=True),
            # THE PULLS' OWN CUT: the alarm and the function's cut of this one certificate; no car is touched by either
            _math_alarm_step("pull-alarm", "B3", "the alarm on the image pulls of a day, with its statement in the function's policy; it cuts "
                             "the pull certificate alone", PULL_ALARMS, "alarm-pulls", "function-policy-pulls",
                             ["function", "function-policy", "pull-attachment"] + notice),
            Step("pull-trip", "B3", "the pull cut run once: the function sets the pull certificate INACTIVE and reads it back; no car is cut",
                 lambda t, r: Built([_invoke(t, r, "invoke-pull-trip", "pull-trip")]), None, kind="action",
                 needs=("function", "function-status", "breaker-role", "pull-attachment"), pre=_pre_pull_trip),
            Step("alarm-test-pulls", "B3", "the alarm pulls set to ALARM once: its action invokes the function, which cuts the pull "
                 "certificate alone", _b_alarm_test("pulls"), None, kind="action", needs=("pull-alarm", "pull-trip")),
            Step("pull-active", "B3", "the pull certificate ACTIVE, for a board day (by its own printed hash each time)", _b_pull_status("ACTIVE"),
                 None, kind="action", needs=("pull-attachment", "alarm-test-pulls"), pre=_pre_pull_active),
            Step("pull-inactive", "B3", "the pull certificate INACTIVE, after the board day", _b_pull_status("INACTIVE"), None, kind="action",
                 needs=("pull-certificate",)),
        ]
    # THE FLEET: after every step, the image transport's included, so that a teardown removes them first; car 2's before
    # car 3's. In the table while its key is given, and whatever the names file says once the state records a step of the car
    if not n.rehearsal:
        for k in t.fleet_cars:
            steps += fleet_table(t, k)
        if n.wish:                                                  # after every step; each car's stand on its own alone (cmd_teardown)
            for car in [0] + t.fleet_cars:
                steps += wish_table(car)
    # THE LINK-LOST NOTICE: last, so that a teardown can take it away alone. With its key, or while one of its steps stands
    if not n.rehearsal and n.link_lost:
        steps += [
            Step("link-lost-rule", "20", "the rule on the service's disconnect events of the thing: a lost link only", _b_link_lost_rule,
                 _j_link_lost_rule, needs=("stream", "rule-role", "thing", "cost-alarms"), listing="rules", pre=_pre_link_lost_rule),
            _alarm_step("link-lost-alarms", "20", "the link-lost notice: a link was lost, or a lost link's line was refused (to the notice topic "
                        "alone)", "alarms-link-lost", ["link-lost-rule", "notice-topic", "alarms"], state=False, pre=_pre_link_lost_alarms),
        ]
    if n.rehearsal:
        kept = [s for s in steps if s.rehearse]
        names = {s.id for s in kept}
        for s in kept:
            s.needs = tuple(x for x in s.needs if x in names)
        return kept
    return steps


# --------------------------------------------------------------------------------------------------- the driver

class Rendered(NamedTuple):
    step: Step
    render: Render
    built: Built


class Twin:
    """One run: the directories, the names, the state, the CLI. `stop` is the one-command stop's run: a state that
    cannot be read does not refuse it (it goes on with a blank one that is never written, and says so in `lacks`)."""

    def __init__(self, state_dir: Path, render_dir: Optional[Path], rehearsal: bool, stop: bool = False) -> None:
        self.top = state_dir
        values, eased = names_given(state_dir, stop=stop)
        self.n = Names(values, rehearsal, stop=stop)
        self.state_dir = state_dir / "rehearsal" if rehearsal else state_dir
        self.render_dir = render_dir if render_dir is not None else state_dir / "render"
        self.stop = stop
        # a stop's names file without a usable operator role (STOP_NEEDS_NOT), or with a fleet key not in its form (FLEET_KEYS): said by
        # the key, with no value, and the stop goes on
        self.lacks: List[str] = ["the names file gives no usable %s (it %s): the stop needs none and goes on; every other command "
                                 "is refused until the key is given in its form" % (key, why) for key, why in sorted(eased.items())]
        if self.n.fleet_unfit:                                      # a stop is held to the account only, not to the fleet's keys
            self.lacks.append("the names file's fleet things are not taken (%s): the stop goes on; every other command is refused until "
                              "they are given in order" % self.n.fleet_unfit)
        self._other: Optional[State] = None
        try:
            self.top_state = State(state_dir)                       # the facts of the account: the endpoint, the canonical id
            self.state = State(self.state_dir) if rehearsal else self.top_state
        except TwinError as e:
            if not stop:
                raise
            self.lacks.append("the state cannot be read (%s): the invoke goes by the names file alone, the state is not written, and "
                              "what `status` says of the certificates stands on no state" % e.name)
            self.top_state = State(state_dir, blank=True)
            self.state = State(self.state_dir, blank=True) if rehearsal else self.top_state
        self.aws = Aws(self.n, self.state_dir)
        if not rehearsal and any(self.state.status(s) in OURS for s in ECR_STEPS + OTA_STEPS):
            # TWIN_ECR FOLLOWS THE TABLE: table() keeps an ECR step that stands whatever the names file says, as row 19's, and
            # with it go the operator policy's ECR grants, the calls of push and of the exit that plan lists, and the exit's ECR rows.
            # Read from the key alone, TWIN_ECR=0 rendered the policy without the grants the steps that stand need. The key takes
            # effect once no ECR step stands
            self.n.ecr = True
        if not rehearsal and any(self.state.status(s) in OURS for s in OTA_STEPS):
            self.n.ota = True                                       # the release steps follow the table as the app's do
        if not rehearsal and any(self.state.status(s) in OURS for s in LINK_LOST_STEPS):
            self.n.link_lost = True                                 # the link-lost notice's steps follow the table too
        if not rehearsal and any(self.state.status(s) not in ("absent", "deleted") for s in E3_STEPS):
            self.n.budget = True                                    # the budget's switch follows the table, as TWIN_ECR does
        if not rehearsal and any(self.state.status(s) not in ("absent", "deleted") for s in WISH_STEPS):
            self.n.wish = True
        if not rehearsal and any(self.state.status(s) in OURS + ("verified",) for s in PULL_STEPS + PULL_ALARM_STEPS):
            self.n.pulls = True
        # THE CODE UPDATE'S GRANT FOLLOWS ITS NEED (update_grant()): the operator policy's lambda:UpdateFunctionCode, and `plan`'s
        # walk of the update's calls. The rehearsal's set has no function
        self.n.update_code = not rehearsal and update_grant(self.state)
        # THE FLEET: the cars in the table, each while its key is given or the state records one of its steps (as the image transport's), and the
        # configuration update's grant, which follows them (config_grant())
        self.fleet_cars: List[int] = [] if rehearsal else [
            k for k in FLEET_CARS if k in self.n.fleet or any(self.state.status(s) not in ("absent", "deleted") for s in fleet_steps(k))]
        self.n.update_config = not rehearsal and config_grant(self)
        self.steps = table(self)
        self.by_id = {s.id: s for s in self.steps}

    def step(self, step_id: str) -> Step:
        if step_id not in self.by_id:
            refuse("step-unknown", "no step of that name is in the table (twinctl plan lists them)")
        return self.by_id[step_id]

    def render(self, step: Step, strict: bool = True) -> Rendered:
        r = Render(self, step.id, strict)
        built = step.build(self, r)
        return Rendered(step, r, built)

    # --- the two states of one directory, and the names they were made under
    def other_state(self) -> State:
        """The state this run does not work on: the rehearsal's for the twin, the twin's for the rehearsal. One baseline,
        one literals file and one set of names serve both."""
        if self._other is None:
            if self.n.rehearsal:
                self._other = self.top_state
            else:
                try:
                    self._other = State(self.top / "rehearsal", blank=self.top_state.frozen)
                except TwinError:
                    if not self.stop:
                        raise
                    self._other = State(self.top / "rehearsal", blank=True)
        return self._other

    def fingerprints(self) -> Dict[str, str]:
        """The present value of each of BOUND_NAMES, salted and hashed: what a state records in place of the names."""
        values = dict(self.n.v, TWIN_REGION=self.n.region)
        s = salt(self.top)
        return {k: fingerprint(s, k, values.get(k, "")) for k in BOUND_NAMES}

    def names_changed(self) -> List[str]:
        """The keys of BOUND_NAMES whose value is no longer the one a state of this directory was made under. A state
        that records none yet takes the present ones with its first write. With the salt gone no fingerprint can be
        compared: that is refused by its own name, not as names that changed (a new salt would make every name read
        as another, with "give those names back" as the only advice)."""
        states = (self.state, self.other_state())
        if not (self.top / "salt").is_file() and any(isinstance(state.data.get("names"), dict) for state in states):
            refuse("salt-missing", "the state directory's file `salt` is gone, and its state records, salted with it, the names it was made "
                   "under: they cannot be compared with the names file's, and no approval printed before holds. Nothing is done. Put "
                   "the file back from a copy of the state directory; or, knowing that the names file is the one the state was made "
                   "under, take the entry `names` out of state.json (and out of rehearsal/state.json): the next write records the "
                   "present names under a new salt, and every render is printed again")
        now = self.fingerprints()
        changed: Set[str] = set()
        for state in (self.state, self.other_state()):
            had = state.data.get("names")
            if isinstance(had, dict):
                changed |= {k for k in BOUND_NAMES if had.get(k) != now[k]}
                # LATE_BOUND: each key held while one of its steps is on record (any record but `absent` and `deleted`), and only once a
                # state recorded its fingerprint (bind_late())
                late = self.late_fingerprints()
                changed |= {k for k, steps in LATE_KEYS.items() if k in had and had[k] != late[k]
                            and any(state.status(s) not in ("absent", "deleted") for s in steps)}
            # a stop whose names file gives no usable role (STOP_NEEDS_NOT) binds no state to "no role": the names a state
            # records with its first write are names every command can be held to
            state.bound = now if all(k in self.n.v or k == "TWIN_REGION" for k in BOUND_NAMES) else None
        return sorted(changed)

    def late_fingerprints(self) -> Dict[str, str]:
        """The present value of each of LATE_BOUND (none given is "", which is a value too), salted and hashed."""
        s = salt(self.top)
        return {k: fingerprint(s, k, self.n.v.get(k, "")) for k in LATE_KEYS}

    def bind_late(self, step_id: str) -> None:
        """BOUND ONCE RECORDED: when a step of a key of LATE_BOUND is recorded, the state records the value the key gives now (the
        pull role for every pull step, the pull thing for pull-thing). Under another value names_changed() refused the command
        already while a step of that key was on record (any record but `absent` and `deleted`), so this writes a first binding, or a
        new one once every step of the key was absent or deleted. For the pull role that is before `apply pull-role` first read the
        role: the owner's `verified` is never taken off the record by twinctl, and holds the binding for good."""
        had = self.state.data.get("names")
        if isinstance(had, dict) and not self.state.frozen:
            late = self.late_fingerprints()
            keys = [k for k, steps in LATE_KEYS.items() if step_id in steps and had.get(k) != late[k]]
            if keys:
                for k in keys:
                    if k in FLEET_BOUND and k in had:                # a car that is gone: erase-car finds its rows by its name
                        self.state.data.setdefault("former_things", {}).setdefault(k, []).append(had[k])
                had.update({k: late[k] for k in keys})
                self.state.save()

    def thing_on_record(self, key: str, name: str) -> bool:
        """Whether this state was made under `name` as `key`'s thing, now or before another car took the key."""
        names, former = self.state.data.get("names"), self.state.data.get("former_things")
        known = [names.get(key)] if isinstance(names, dict) else []
        known += former.get(key, []) if isinstance(former, dict) else []
        return fingerprint(salt(self.top), key, name) in known

    def standing(self) -> List[str]:
        """The steps either state records as made here and not yet deleted."""
        return [s for state in (self.state, self.other_state()) for s, e in state.data["steps"].items() if e.get("status") in OURS]

    # --- the literals: written by this file, read by the redactor and the scanner
    def own_literals(self) -> Dict[str, List[str]]:
        n, v = self.n, self.n.v
        kinds: Dict[str, List[str]] = {"prefix": [n.prefix], "thing": [v["TWIN_THING"]], "bucket-suffix": [v["TWIN_BUCKET_SUFFIX"]],
                                       "account": [n.account], "operator-role": [n.operator_role], "profile": [n.profile]}
        if not n.operator_role:                                     # a stop without a usable role: no literal is made of nothing
            del kinds["operator-role"]
        if "TWIN_NOTICE_ADDRESS" in v:
            kinds["notice-address"] = [v["TWIN_NOTICE_ADDRESS"]]
        if n.pull_role:                                             # the owner's name for the pull role, and the pull thing's
            kinds["pull-role"] = [n.pull_role]
        if n.pull_thing:
            kinds["pull-thing"] = [n.pull_thing]
        if n.fleet:                                                 # each car's thing given, and below each car's certificate
            kinds["fleet-thing"] = [n.fleet[k] for k in sorted(n.fleet)]
        other = self.other_state()
        facts = [f for fact, unconfirmed in CERT_FACTS.values() for f in (fact, unconfirmed)]
        certs = sorted({x for state in (self.state, other) for x in (state.fact(f) for f in facts) if x})
        if certs:
            kinds["certificate-id"] = certs
        for kind, fact in (("endpoint-prefix", "endpoint_prefix"), ("canonical-user-id", "canonical_user_id")):
            if self.top_state.fact(fact):
                kinds[kind] = [str(self.top_state.fact(fact))]
        return kinds

    def write_literals(self) -> None:
        """<state>/literals.json, from the names file and the state. A value under MIN_LITERAL characters, or one a
        search of this work tree finds, is refused by its position: a literal is taken out wherever its characters
        stand, so a short or a common one would cut into every record that only happens to hold it."""
        path = self.top / REDACT.LITERALS_FILE
        mine = self.own_literals()
        for kind in sorted(mine):
            for i, value in enumerate(mine[kind], 1):
                if len(value) < MIN_LITERAL:
                    refuse("literal-too-short", "value %d of the kind %s has %d character(s): a literal twinctl writes has %d or more "
                           "(the value is not printed)" % (i, kind, len(value), MIN_LITERAL))
        found = tree_search([v for kind in sorted(mine) for v in mine[kind]])
        for kind in sorted(mine):
            for i, value in enumerate(mine[kind], 1):
                if found.get(value):
                    refuse("literal-in-the-work-tree", "value %d of the kind %s is found in %d file(s) of this work tree: as a literal it "
                           "would be cut out of every record that says it, and the tree would hold an identifier (the value is not "
                           "printed)" % (i, kind, found[value]))
        merged: Dict[str, List[str]] = {}
        if path.is_file():
            try:
                old = json.loads(path.read_text(encoding="utf-8"))["literals"]
                merged = {k: list(v) for k, v in old.items() if k not in OWN_KINDS}        # the owner's own kinds are kept as they are
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                refuse("literals-unreadable", "the state directory's literals file is not in its form: it is not overwritten blindly")
        merged.update(mine)
        REDACT.Literals(merged)                                     # its own rules: a value a mask spells, a padded one
        write_atomic(path, dump({"v": REDACT.LITERALS_VERSION, "literals": merged}).encode("ascii"))

    def refresh_literals(self) -> None:
        self.write_literals()
        self.load_literals()

    def load_literals(self) -> None:
        """Give the redactor the state's literals, and refuse to go on when the file is behind what the state knows."""
        try:
            REDACT.load_literals(self.top)
        except REDACT.LiteralsError as e:
            refuse("literals-refused", "%s. `twinctl literals` writes the file from the names file and the state" % e)
        doc = json.loads((self.top / REDACT.LITERALS_FILE).read_text(encoding="utf-8"))["literals"]
        behind = [kind for kind, values in sorted(self.own_literals().items()) if not set(values) <= set(doc.get(kind, []))]
        if behind:
            refuse("literals-behind", "the literals file does not hold every value of the kind(s) %s that the names file and the state "
                   "now give: `twinctl literals` writes it" % ", ".join(behind))
        OUT.use(doc)


OWN_KINDS = ("prefix", "thing", "bucket-suffix", "account", "operator-role", "profile", "notice-address", "certificate-id",
             "endpoint-prefix", "canonical-user-id", "pull-role", "pull-thing", "fleet-thing")
SKIP_DIRS = (".git", "__pycache__", ".mypy_cache", ".ruff_cache", ".pytest_cache")


def tree_search(values: Sequence[str], root: Optional[Path] = None) -> Dict[str, int]:
    """In how many files of the work tree each value stands. Every file but git's own store and the tools' caches."""
    needles = [(v, v.encode("utf-8")) for v in values]
    found = {v: 0 for v in values}
    for d, dirs, files in os.walk(str(root or REPO)):
        dirs[:] = [x for x in dirs if x not in SKIP_DIRS]
        for name in files:
            try:
                data = Path(d, name).read_bytes()
            except OSError:
                continue
            for value, needle in needles:
                if needle in data:
                    found[value] += 1
    return found


def render_hash(t: Twin, rd: Rendered, mode: str, calls: Sequence[Call], extra: Any = None) -> str:
    """The render's sha256: the step, what is to be done, every call and every document, and the profile and the role
    the calls would be sent under (they are in no call's own arguments: the runner adds the profile, and the role is
    what the caller is held to), salted with a value that stays in the state directory (the printed hash then says
    nothing about the names it covers)."""
    place = rd.render.dir.as_posix()
    body = {"step": rd.step.id, "mode": mode, "rehearsal": t.n.rehearsal, "extra": extra, "sent_as": [t.n.profile, t.n.operator_role],
            "calls": [[a.replace(place, "<render>") for a in c.argv()] for c in calls],
            "documents": {name: hashlib.sha256(text.encode("ascii")).hexdigest() for name, text in sorted(rd.render.texts.items())}}
    body["inputs"] = dict(rd.render.inputs)                         # the CONTENT of every file a create uploads (the zip, the signing request)
    return hashlib.sha256(salt(t.top) + json.dumps(body, sort_keys=True).encode("utf-8")).hexdigest()


def show_calls(calls: Sequence[Call]) -> None:
    for c in calls:
        say("  aws " + shlex.join(c.argv()))


def show_render(t: Twin, rd: Rendered, mode: str, calls: Sequence[Call], digest: str, note: str = "", go_on: bool = True) -> None:
    say("%s %s (row %s): %s" % (mode, rd.step.id, rd.step.row, rd.step.title))
    say("%d call(s), %d document(s):" % (len(calls), len(rd.render.texts)))
    show_calls(calls)
    for name, text in sorted(rd.render.texts.items()):
        say("  document %s.json:" % name)
        say(text, as_json=True)
    for key, content in sorted(rd.render.inputs.items()):           # what the approval covers of a file: its content
        say("  input %s: sha256 %s%s" % (key, content, ("; as the service reports a function's code: " + code_sha256(content))
                                         if key == "TWIN_BREAKER_ZIP" else ""))
    if note:
        say(note)
    say("the unredacted documents: %s" % rd.render.dir)
    say("render sha256: %s" % digest)
    if go_on:                                                       # a render that is never applied names no approval
        say("to go on, once the owner said yes to this step: twinctl %s %s --approve %s:%s" % (mode, rd.step.id, rd.step.id, digest))


def approvals(t: Twin) -> List[Dict[str, Any]]:
    """The records of approvals.jsonl, in the order they were written: `shown` (a render was printed), `used` (its
    approval came back and the caller was the operator role: the trail of what was given), `spent` (it let its calls
    through). A line that cannot be read, such as one a write was cut in, is passed over: it can only fail to match."""
    path = t.top / "approvals.jsonl"
    if not path.is_file():
        return []
    out = []
    for line in path.read_text(encoding="utf-8", errors="replace").split("\n"):
        try:
            entry = json.loads(line) if line.strip() else None
        except ValueError:
            continue
        if isinstance(entry, dict):
            out.append(entry)
    return out


def note_approval(t: Twin, step: str, mode: str, digest: str, event: str) -> None:
    path = t.top / "approvals.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    cut = path.is_file() and path.stat().st_size > 0 and not path.read_bytes().endswith(b"\n")       # a record starts on a line of its own
    with open(str(path), "a", encoding="utf-8", newline="\n") as f:
        f.write(("\n" if cut else "") + json.dumps({"step": step, "mode": mode, "rehearsal": t.n.rehearsal, "hash": digest, "event": event,
                                                    "at": now()}, sort_keys=True) + "\n")


def spend(t: Twin, step: str, mode: str, digest: str) -> None:
    """ONE PRINTING OF A RENDER LETS ONE RUN OF ITS CALLS THROUGH. Called right before the first call that changes the
    account. A render that did not change has the same hash, so the hash alone cannot tell the approval of a second
    create (create, delete, create: three approved steps) from the first one given again, nor a second run of an
    action from the first. Reading a step again with the approval it was made with sends nothing and spends nothing;
    an approval that was refused before anything was sent is not spent either."""
    fresh = False
    for a in approvals(t):
        if a.get("step") == step and a.get("mode") == mode and a.get("hash") == digest and a.get("rehearsal") == t.n.rehearsal:
            fresh = a.get("event") == "shown" or (fresh and a.get("event") != "spent")
    if not fresh:
        refuse("approval-spent", "this approval already let its calls through once, and an approval is for ONE run of what was "
               "printed: nothing was sent. Print the render again; the owner says yes to it again")
    note_approval(t, step, mode, digest, "spent")


def approved(t: Twin, step: str, mode: str, digest: str, approve: Optional[str]) -> bool:
    """Whether `approve` is the approval of this step's render as it is now. The script cannot tell who typed it."""
    if approve is None:
        return False
    name, sep, given = approve.partition(":")
    if not sep or name != step:
        refuse("approval-for-another-step", "the approval names another step than the one asked for: nothing was done")
    if given != digest:
        refuse("approval-for-another-render", "the approval's hash is not the hash of this step's render as it is now (a template, a "
               "name or the state changed since it was printed): nothing was done; print the render again")
    if not any(a.get("step") == step and a.get("mode") == mode and a.get("hash") == digest and a.get("event") == "shown"
               and a.get("rehearsal") == t.n.rehearsal for a in approvals(t)):
        refuse("approval-never-shown", "this render was never printed: an approval is for what was shown; nothing was done")
    return True


def hold_names(t: Twin, command: str, again: bool) -> None:
    """Refuse a command under other names than the ones this state directory's records were made under. The state says
    that a step was made; the render that reads, changes or deletes it is printed with every name masked, so nothing
    the owner approves would show that the name is another (a bucket of another suffix, deleted on the word of a state
    that never made it). The way out when nothing stands: `literals`, then `baseline --again`, which takes the names.

    THE STOP IS NOT HELD TO THE ROLE OR TO THE PROFILE (`trip` is held to the account
    only). Those two are bound so that no approval printed under one role or profile runs under another; a trip takes no
    approval, sends one invoke and reads, and a profile renamed in the CLI's own configuration while the twin is live
    must not cost the one-command stop. Under another role or profile than the state's the trip goes on, under the
    profile the names file gives now, and says so. The bucket's suffix and the notice's switch do not hold it either:
    no call of a stop is made of them. Every other name still holds it: the
    account, the region, the prefix and the thing are what its invoke and its four calls by hand are made of."""
    changed = t.names_changed()
    if command == "trip":
        # nor to the image transport's pull role and pull thing (LATE_BOUND), nor to the fleet's things (FLEET_BOUND): no call of a stop is made of
        # any of them
        not_held = STOP_NOT_HELD + tuple(LATE_KEYS)                # the budget's switch too: no call of a stop is made of it
        eased = [k for k in changed if k in not_held]
        eased = [k for k in eased if k in t.n.v]                    # one the names file gives no usable value of is said already (Twin)
        changed = [k for k in changed if k not in not_held]
        late = [what for k, what in (("TWIN_PULL_ROLE", "the pull role"), ("TWIN_PULL_THING", "the pull thing")) if k in eased]
        if eased and not changed:
            t.lacks.append("the names file gives another value than this state's records were made under for %s (no value is printed): "
                           "the stop is held to the account and not to the operator role, the profile, the bucket's suffix or "
                           "the notice's switch%s, and goes on under the "
                           "profile the names file gives now" % (", ".join(eased), " (nor to %s)" % " or ".join(late) if late else ""))
    if not changed:
        return
    standing = len(t.standing())
    if not standing and (command == "literals" or (command == "baseline" and again)):
        return
    refuse("names-changed", "the names file and the environment no longer give what this state directory's records were made under "
           "(%s; no value is printed): nothing is done under other names than the state's. %s"
           % (", ".join(changed), ("%d step(s) are recorded as standing under the state's names: give those names back" % standing)
              if standing else "Nothing is recorded as standing: give the names back, or let `twinctl literals` and then `twinctl baseline "
              "--again` take the new ones, with a baseline of their own and no step recorded"))


def require_caller(t: Twin) -> None:
    """Refuse unless the caller is an assumed session of the operator role of the names file, in its account. THE FIRST
    CALL OF EVERY COMMAND THAT SENDS ONE, the commands that only read among them: a profile is repointed in the
    CLI's own configuration without any approval, and a read that another account answers is a wrong verdict on this
    one (`verify-gone` said gone on an empty account's listings while the twin stood).
    The reads are held to the role as the writes are: these commands use the operator profile."""
    got = t.aws.read(c_identity())
    arn, account = str((got or {}).get("Arn", "")), str((got or {}).get("Account", ""))
    if account != t.n.account:
        refuse("identity-other-account", "the caller's account is not the account of the names file: nothing was done")
    if not re.fullmatch(r"arn:aws:sts::%s:assumed-role/%s/[^/\s]+" % (re.escape(t.n.account), re.escape(t.n.operator_role)), arn):
        refuse("identity-not-the-operator-role", "the caller is not an assumed session of the operator role the names file names (an "
               "IAM user, another role, the root): nothing was done")
    t.aws.identified()


def require_operator(t: Twin) -> None:
    """The caller held as in require_caller(), and only then the runner armed for the calls that change the account."""
    require_caller(t)
    t.aws.arm()


def needs_closure(t: Twin, step_id: str) -> Set[str]:
    """Every step `step_id` stands on, through any chain of `needs`, of every kind."""
    needs = {s.id: s.needs for s in t.steps}
    seen: Set[str] = set()
    todo = list(needs.get(step_id, ()))
    while todo:
        need = todo.pop()
        if need not in seen:
            seen.add(need)
            todo += list(needs.get(need, ()))
    return seen


def dependents(t: Twin, step_id: str) -> List[Step]:
    """The actions and the owner-made steps that stand on `step_id`: it is among their `needs`, followed to the end."""
    needs = {s.id: s.needs for s in t.steps}
    out = []
    for s in t.steps:
        if s.kind not in ("action", "owner"):
            continue
        seen: Set[str] = set()
        todo = list(s.needs)
        while todo:
            need = todo.pop()
            if need not in seen:
                seen.add(need)
                todo += list(needs.get(need, ()))
        if step_id in seen:
            out.append(s)
    return out


def take_back(t: Twin, step_id: str, why: str) -> None:
    """A RECORD DOES NOT OUTLIVE WHAT IT STOOD ON. An action's `done` says that the breaker ran, an owner-made step's
    `verified` that a role was read as rendered: of the function, the certificate, the alarms as they were then. When
    one of those is deleted or made anew, the records that stand on it, directly or through other steps, become
    `stale`, and a step that needs one of them is refused until it was applied again (after
    the function was made again from another zip, go-live passed on a dry trip the new function never ran; after the
    certificate was made again, the function was created on a role whose policy named the old one)."""
    taken = [s.id for s in dependents(t, step_id) if t.state.status(s.id) in ("done", "verified")]
    for sid in taken:
        t.state.record(sid, status=STALE, stale_for=step_id)
    if taken:
        say("%s %s: %d record(s) stood on this step as it was and are taken back (%s): each is applied again before a step that "
            "needs it." % (why, step_id, len(taken), ", ".join(taken)))


def observe(t: Twin, rd: Rendered) -> Tuple[bool, List[str]]:
    """The step's proving reads, judged: (whether anything of it is there, what differs from the render)."""
    got = {key: t.aws.read(call, rd.step.id) for key, call in rd.built.reads}
    if rd.step.judge is None:
        return False, []
    return rd.step.judge(t, rd.render, got)


def need_baseline(t: Twin) -> Dict[str, List[str]]:
    path = t.top / "baseline.json"
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        return {k: [str(x) for x in v] for k, v in doc["listings"].items()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        refuse("no-baseline", "the state directory holds no baseline: `twinctl baseline` stores what every listing returns before the "
               "first create")


# --- apply

# What the refusal of a step that exists and is not ours adds, for the one step the owner may adopt.
ADOPTION = {"iot-log-group": ". IoT makes this group itself once logging was ever on in the region. The owner's choice: delete it by hand "
                             "first (its events go with it), or keep it and set TWIN_IOT_LOG_GROUP_ADOPT=1 in the names file: the step "
                             "then only reads it, and the driver never creates or deletes it"}


def cmd_apply(t: Twin, step_id: str, approve: Optional[str]) -> int:
    step = t.step(step_id)
    if step.kind == "empty":
        refuse("step-teardown-only", "this step only exists in teardown")
    rd = t.render(step)
    rd.render.write()
    if step.id == "budget":
        return apply_budget(t, rd, approve)
    if step.id == "operator-budget-policy":
        return apply_budget_policy(t, rd)
    if step.kind == "owner":
        return apply_owner(t, rd)
    if step.kind == "appears" and not rd.built.creates:
        # the twin's shadows are approved with go-live; a fleet car's with its fleet-active-k, and torn down by their own step
        car = re.fullmatch(r"fleet-shadows-([0-9])", step.id)
        approved_with = "go-live" if car is None else "`fleet-active-%s`" % car.group(1)
        say("%s has no create call: the two named shadows appear with the connector's first update and the first desired write, and "
            "are approved with %s. `status` lists them; `teardown %s` deletes them before the thing." % (step.id, approved_with, step.id))
        return EXIT_OK
    if rd.render.provisional:
        refuse("render-provisional", "this step's render stands on a value the state does not hold yet (%s): the step that creates it "
               "comes first" % ", ".join(sorted(rd.render.provisional)))
    digest = render_hash(t, rd, "apply", rd.built.creates)
    if rd.render.unfit is not None:
        # printed, so that it says which it is, and refused: with an approval or without one, before anything is read or sent.
        # It is not recorded as shown: no approval is for it
        if approve is None:
            show_render(t, rd, "apply", rd.built.creates, digest, note="  " + rd.render.unfit[1], go_on=False)
        refuse(*rd.render.unfit)
    if not approved(t, step.id, "apply", digest, approve):
        show_render(t, rd, "apply", rd.built.creates, digest)
        note_approval(t, step.id, "apply", digest, "shown")
        return EXIT_SHOWN
    for need in step.needs:
        if t.state.status(need) not in ("created", "verified", "done"):
            refuse("step-needs", "the step %s is not recorded as made and proven, and this step stands on it" % need)
    if t.state.status("function") == "updating" and "function" in needs_closure(t, step.id):
        # what stands on the function through the dry trip (go-live-rule, the alarm tests, reattach-policy) is not applied while the
        # update is unsettled: nothing is read or sent. The words name no kind: a code's or a configuration's
        refuse("still-updating", "the function's update is on record and not settled, and this step stands on the function: "
               "`twinctl status`, `twinctl update-code function` or `twinctl update-config function` reads the function and settles the "
               "record first; nothing was sent")
    need_baseline(t)
    require_operator(t)
    note_approval(t, step.id, "apply", digest, "used")
    if step.pre is not None:
        why = step.pre(t, rd.render)
        if why:
            refuse("precondition", why)
    if step.kind == "action":
        return apply_action(t, rd, digest)
    status = t.state.status(step.id)
    present, diffs = observe(t, rd)
    if present and status not in OURS:
        refuse("exists-not-ours", "something of this step already exists and the state does not record it as made here: it is not "
               "touched, and not adopted" + ADOPTION.get(step.id, ""))
    if status in ("creating", "partial"):
        refuse("half-made", "an earlier run stopped half-way in this step: `twinctl teardown %s` finishes it off, then apply again" % step.id)
    if status == "deleting":
        # found or not: a delete that was accepted may complete later, and one read that finds nothing is not yet the record
        # that it is gone (the step was made again at once, although its teardown had said this)
        refuse("still-deleting", "this step is recorded as being deleted (something of it is %s): `twinctl verify-gone %s` records it "
               "as deleted once it is not found, or its teardown is run again; only then is it made again"
               % ("still read" if present else "not read any more", step.id))
    if status == "updating":
        refuse("still-updating", STILL_UPDATING)
    if status in ("created", "unverified"):
        if not rd.built.reads:
            # no id in the state to read it by (the certificate): "nothing of it is found" would be the word of no read at all
            refuse("nothing-to-read", "the state records this step as made and holds no id to read it by: nothing was read, so it is "
                   "neither found nor gone, and nothing is made on top of it. `twinctl recover %s` puts the id back from the reply "
                   "this state directory holds; `twinctl verify-gone` lists what the account holds beyond the baseline" % step.id)
        if not present:
            refuse("recorded-not-found", "the state records this step as made and nothing of it is found: `twinctl teardown %s` clears "
                   "the record" % step.id + (". " + after_a_trip(t) if step.id in GO_LIVE else ""))
        diffs = diffs + input_diffs(t, rd)                          # the render that was approved names each file by its content
        return settle(t, rd, diffs, made=False, digest=digest)
    if step.id in RECOVERABLE and step.listing:
        # A step that is read by an id only a reply gives (the certificate) cannot be read by a name before its create, as
        # every other step is ("exists and is not ours"): its listing is the one read that sees what an earlier create of it
        # made and no state names. The teardown of a create whose outcome is not known takes the record back on ONE read of
        # that listing, and a listing may not show yet what was just made (not established for the real one): read again
        # here, it refuses a second certificate on top of the first
        stray = unknown_names(t, step)
        if stray:
            refuse("listed-not-ours", "the account lists %d name(s) of this step's kind that neither the baseline nor the state knows "
                   "(what a create whose reply was lost had made, or one made outside twinctl): nothing is created on top of it, and "
                   "it is not adopted. `twinctl verify-gone` lists what the account holds beyond the baseline; it is deleted by hand "
                   "(sdv/cloud/README.md says how), and this step is then applied again" % stray)
    spend(t, step.id, "apply", digest)
    t.state.record(step.id, status="creating", render=digest, done=[], sent=[], inputs=dict(rd.render.inputs))
    t.bind_late(step.id)                                            # a pull step: the pull role is bound from here on
    take_back(t, step.id, "apply")                                  # made anew: what stood on it stood on what it was before
    if step.changes_set:
        take_back_set(t, step.id, "apply")                          # a car joins the breaker's set
    for i, call in enumerate(rd.built.creates):
        # ON RECORD BEFORE IT IS SENT, AND IT STAYS THERE HOWEVER IT ENDED. A create may go through and its reply be lost: a
        # reply that is no JSON, a CLI that does not come to its end, a run that ends there. `done` alone then said "no create
        # call went through", and the teardown of a step read by an id only a reply gives (the certificate) took the record
        # back while the account held one
        t.state.record(step.id, sent=t.state.sent(step.id) + [i])
        reply = t.aws.run(call, step.id)
        if reply.rc != 0:
            # NO ERROR CODE IS TAKEN FOR "NOTHING WAS MADE". An error the service answered was once taken off the record as a
            # call that did not go through; a 5xx does not say that (the certificate was made, the
            # answer was InternalFailure, the teardown took the record back unread and the next apply made a second one). Which
            # codes are certain refusals is from memory, so none is trusted: the call stays on record as sent, and the
            # teardown's one read of the listing says whether anything of it stands
            t.state.record(step.id, status="partial")
            say("apply %s: call %d of %d failed (%s %s: %s). The state records what was made; `twinctl teardown %s` finishes from it."
                % (step.id, i + 1, len(rd.built.creates), call.service, call.op, reply.code, step.id), err=True)
            return EXIT_REFUSED
        t.state.record(step.id, done=t.state.done(step.id) + [i])
        if step.after is not None:
            step.after(t, i, reply.obj)
    rd = t.render(step)                                             # with what the replies taught (the certificate's id)
    rd.render.write()
    present, diffs = observe(t, rd)
    if not present:
        diffs = ["nothing of it is found after its create calls"]
    return settle(t, rd, diffs, made=True, digest=digest)


def settle(t: Twin, rd: Rendered, diffs: List[str], made: bool, digest: str) -> int:
    step = rd.step
    if diffs:
        if made or t.state.status(step.id) != "created":
            t.state.record(step.id, status="unverified")
        say("apply %s: %s, and what is read back is not the render:" % (step.id, "made" if made else "already made"), err=True)
        for d in diffs:
            say("  - " + d, err=True)
        if not made and (t.state.data["steps"].get(step.id, {}).get("render") not in (None, digest) or input_diffs(t, rd)):
            # row 19's "the alarm made again": another ActionType or threshold is another render of a step that stands; and so
            # is another zip or signing request at the path (or one the state cannot tell from the first)
            say("this render is not the one the step was made from (a name, a template, a threshold or a file it uploads changed "
                "since): what stands is the old render's, and reading it again will not change that. To have the new one, tear the "
                "step down, with the steps that stand on it, and apply it again.", err=True)
        else:
            say("apply again with the same approval reads it once more; nothing is created twice.", err=True)
        return EXIT_REFUSED
    t.state.record(step.id, status="created")
    say("apply %s: %s; read back, as rendered; recorded." % (step.id, "made" if made else "already made, nothing was created"))
    return EXIT_OK


def apply_owner(t: Twin, rd: Rendered) -> int:
    """A step the owner makes by hand: the render is what the owner makes it from; this reads the proof."""
    step = rd.step
    say("%s (row %s): %s" % (step.id, step.row, step.title))
    if rd.render.provisional:
        say("its render stands on a value the state does not hold yet (%s): it is rendered again once that exists"
            % ", ".join(sorted(rd.render.provisional)))
    for name, text in sorted(rd.render.texts.items()):
        say("  document %s.json:" % name)
        say(text, as_json=True)
    if rd.render.texts:
        say("the unredacted documents, to make it from: %s" % rd.render.dir)
    if "operator-erase-policy" in rd.render.texts:
        say("operator-erase-policy.json is a managed policy (its name: the role's and -erase), not a part of the role's own: the owner makes "
            "it and attaches it for an erase-car, and takes it off afterwards. It is NOT read back here.")
    for need in step.needs:
        if t.state.status(need) not in ("created", "verified", "done"):
            refuse("step-needs", "the step %s is not recorded as made and proven, and this step stands on it" % need)
    require_caller(t)
    present, diffs = observe(t, rd)
    if not present:
        say("it is not there yet: the owner makes it by hand; this command only reads." if step.id.endswith("-role") else
            "it is not there: nothing is adopted. Without TWIN_IOT_LOG_GROUP_ADOPT the driver makes this step itself.", err=True)
        return EXIT_REFUSED
    if diffs or rd.render.provisional:
        for d in diffs:
            say("  - " + d, err=True)
        say("it is there and is not the render.", err=True)
        return EXIT_REFUSED
    t.state.record(step.id, status="verified")
    t.bind_late(step.id)
    say("%s: read, as rendered; recorded." % step.id)
    return EXIT_OK


def _show_documents(rd: Rendered) -> None:
    say("%s (row %s): %s" % (rd.step.id, rd.step.row, rd.step.title))
    for name, text in sorted(rd.render.texts.items()):
        say("  document %s.json:" % name)
        say(text, as_json=True)


def apply_budget_policy(t: Twin, rd: Rendered) -> int:
    """`apply operator-budget-policy`, in apply_owner()'s form: the render printed and its unredacted directory named "to make it
    from"; the operator role's attachments, the policy and its default version read; `verified` only when the document is the
    render and the attachments are this policy alone. Its own reads denied mean that the policy is not attached, and say so."""
    step = rd.step
    _show_documents(rd)
    say("the unredacted documents, to make it from: %s" % rd.render.dir)
    require_caller(t)
    try:
        present, diffs = e3_observe(t, rd)
    except _Denied:
        say("%s: not read (denied): the policy is not attached to the operator role, or its document does not grant its own reads "
            "(IAM's answer to a read the role is not allowed). "
            "The owner makes it from this render, attaches it to the operator role, and this is run again; nothing is recorded." % step.id,
            err=True)
        return EXIT_REFUSED
    if not present:
        say("it is not there yet: the owner makes it from this render and attaches it to the operator role, by hand; this command only "
            "reads.", err=True)
        return EXIT_REFUSED
    if diffs:
        for d in diffs:
            say("  - differs: " + d, err=True)
        say("it is there and is not the render: the owner changes what is named, by hand (the policy's document, or the role's "
            "attachments: no ARN is printed), and this is run again; nothing is recorded.", err=True)
        return EXIT_REFUSED
    t.state.record(step.id, status="verified")
    t.bind_late(step.id)
    say("%s: read, as rendered; recorded." % step.id)
    return EXIT_OK


def write_budget_file(t: Twin, call: Call, digest: str) -> Path:
    """<state>/budget-by-hand.txt: the owner's one CLI line, with the two render files and the account, UNREDACTED, in the
    form of trip-by-hand.txt (lines to run and comment lines, LF). The file's place is printed, its content never."""
    lines = ["# twinctl apply budget: the owner's one call by hand, written at %s for the render whose sha256 is %s." % (now(), digest),
             "# Run it once, under the owner's own identity: the operator role holds no write of Budgets. The two files it names are the",
             "# render's, unredacted. Then the budget is read back and held to that render: twinctl apply budget --approve budget:%s" % digest,
             "aws " + shlex.join(call.argv())]
    path = t.top / BUDGET_FILE
    write_atomic(path, ("\n".join(lines) + "\n").encode("utf-8"))
    return path


def apply_budget(t: Twin, rd: Rendered, approve: Optional[str]) -> int:
    """`apply budget`, an owner's step HELD BY ITS HASH. Without an approval: the render printed, redacted, with its sha256 (over
    the owner's one call and the two documents), the file by hand written, nothing read, the printing recorded `shown`. With
    --approve budget:HASH, after the owner made the budget: the hash held to the render as it is now, the caller to the operator
    role, the approval spent (one printing, one run), the budget, its alerts and their subscribers read, and `verified` recorded
    with the approved hash only when every field reads as rendered. A field that differs is named by its field, never by its value,
    and nothing is recorded. No call of this writes to Budgets: the approval binds the read-back to the render, and grants nothing."""
    step = rd.step
    calls = [c_create_budget(t, rd.render)]
    digest = render_hash(t, rd, "apply", calls)
    if not approved(t, step.id, "apply", digest, approve):
        path = write_budget_file(t, calls[0], digest)
        _show_documents(rd)
        say("the owner's one call by hand, under the owner's own identity, is in %s: its content is not printed (it holds the account and "
            "the render's paths, unredacted)" % path)
        say("the unredacted documents: %s" % rd.render.dir)
        say("render sha256: %s" % digest)
        say("to go on, once the owner made the budget from that file's line: twinctl apply %s --approve %s:%s" % (step.id, step.id, digest))
        note_approval(t, step.id, "apply", digest, "shown")
        return EXIT_SHOWN
    for need in step.needs:
        if t.state.status(need) not in ("created", "verified", "done"):
            refuse("step-needs", "the step %s is not recorded as made and proven, and this step stands on it" % need)
    require_operator(t)
    note_approval(t, step.id, "apply", digest, "used")
    spend(t, step.id, "apply", digest)
    try:
        present, diffs = e3_observe(t, rd)
    except _Denied:
        say("%s: not read (denied): the operator role reads the budget only through operator-budget-policy, attached; nothing is recorded, "
            "and this approval is spent: print and approve again" % step.id, err=True)
        return EXIT_REFUSED
    if not present:
        say("%s: not found: the owner makes it by the one line of %s in the state directory (`twinctl apply %s` writes it again); nothing "
            "is recorded, and this approval is spent: print and approve again" % (step.id, BUDGET_FILE, step.id), err=True)
        return EXIT_REFUSED
    if diffs:
        for d in diffs:
            say("  - differs: " + d, err=True)
        say("%s: it is there and reads otherwise than the render in the field(s) named (no value is printed): each is changed by hand to "
            "the render's, or the budget is deleted and made again by the line of %s; nothing is recorded, and this approval is spent: "
            "print and approve again" % (step.id, BUDGET_FILE), err=True)
        return EXIT_REFUSED
    t.state.record(step.id, status="verified", render=digest)
    t.bind_late(step.id)
    say("%s: read, as rendered; recorded." % step.id)
    return EXIT_OK


def apply_action(t: Twin, rd: Rendered, digest: str) -> int:
    """A step that makes nothing: an invoke, a state change. One printing of its render lets it run once (spend()): an
    approval given again is refused until the render was printed again. What it shows is read after it.
    ITS `done` IS THE RECORD OF ITS LAST RUN. A run that does not come to its end (a call that fails, an invoke that ends in
    a function error, a reply that cannot be read) takes the record of an earlier run back, with what stood on it
    (run_failed()); a first run that fails leaves none."""
    step = rd.step
    spend(t, step.id, "apply", digest)
    for i, call in enumerate(rd.built.creates):
        try:
            reply = t.aws.run(call, step.id)
        except TwinError as e:
            if e.name in OUTCOME_UNKNOWN:                           # the call was sent and how it ended is not known: no run to its end
                run_failed(t, step.id)
            raise
        if reply.rc != 0:
            say("apply %s: call %d of %d failed (%s %s: %s)." % (step.id, i + 1, len(rd.built.creates), call.service, call.op, reply.code),
                err=True)
            run_failed(t, step.id)
            return EXIT_REFUSED
        if call.service == "lambda" and call.op == "invoke":
            why = invoke_verdict(reply.obj)
            if why:
                say("apply %s: %s" % (step.id, why), err=True)
                say(error_said(Path(call.args[-1]), step.id), err=True)
                run_failed(t, step.id)
                return EXIT_REFUSED
        if step.after is not None:
            step.after(t, i, reply.obj)
    t.state.record(step.id, status="done", render=digest)
    t.bind_late(step.id)
    say("apply %s: done; recorded. `twinctl status` shows what it left." % step.id)
    if step.id == "function-status":
        say(status_facts(Path(rd.built.creates[0].args[-1])))
        say(ADDRESSES_NOTE)
    if step.id in ("dry-trip", "pull-trip"):
        say(trip_facts(Path(rd.built.creates[0].args[-1]), step.id))
    return EXIT_OK


# The runner's refusals after which a call may have gone through: the CLI did not come to its end, or answered what is no
# JSON. Its other refusals (no CLI, a forbidden option, a runner that is not armed) are raised before anything is sent.
OUTCOME_UNKNOWN: Tuple[str, ...] = ("cli-failed", "reply-unreadable")


def run_failed(t: Twin, step_id: str) -> None:
    """AN ACTION'S `done` IS THE RECORD OF ITS LAST RUN, not of one run among several: the alarm tests and go-live stand on
    "the dry trip ran to its end", and after a run that did not they stood on the earlier one.
    So a run that does not come to its end takes that record back to `stale`, and with it every record that stands on
    it (take_back()); applied again and run to its end, the action is `done` again, and what stood on it is applied
    again, each by itself. A first run that fails has no record to take back and leaves the step as it was."""
    if t.state.status(step_id) != "done":
        return
    t.state.record(step_id, status=STALE, stale_for=step_id)
    say("apply %s: this run did not come to its end, so the record of its earlier run is taken back: the step is applied again, and "
        "runs to its end, before a step that needs it." % step_id, err=True)
    take_back(t, step_id, "apply")


# --- update-code: the function's code replaced in place

UPDATE_NOTE = ("  this replaces the code alone: the function's name, ARN, role, configuration, concurrency, policy and alarms are in no call "
               "of it. Before it the function is read and held to its render in everything but its code; after it its CodeSha256 is "
               "read back. It needs %s on the function in the operator role: the role's render holds it while an update is due or on "
               "record (`twinctl apply operator-role` prints it and reads the role), and the role is changed by the owner, by hand "
               "(IAM)" % UPDATE_ACTION)
UNSETTLED = ("The state records the function as `updating`, with the call on record: nothing is retried. `twinctl status` or `twinctl "
             "update-code function` reads the function's code and settles the record to the zip it is.")


def _sha_code(value: Any) -> Optional[str]:
    """A sha256 the state recorded, in the form the service reports a function's code in; None for what is no such hash."""
    return code_sha256(value) if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) else None


def run_again(t: Twin, by: Step = FUNCTION_CODE) -> List[str]:
    """What ran on the code that was there before, recorded as needing to run again: function-status and the dry trip, each
    whose last run is on record as `done`, become `stale` for the code update. A record that is stale already stays as it is.
    A RECORD DOES NOT OUTLIVE WHAT IT STOOD ON, and the alarm tests and reattach-policy stood on that code through the dry trip
    (go-live passed on a breaker the new code never ran): every other record that stands on the
    function is taken back, as when the function is made anew (take_back()). That runs nothing; on a twin that is live the
    dry trip and each alarm test cut as a trip does when they run again. `by` is the update: the code's (FUNCTION_CODE), or the
    time-out's and the environment's (FUNCTION_CONFIG), which takes back the same records."""
    marked = [sid for sid in RUN_AGAIN if t.state.status(sid) == "done"]
    for sid in marked:
        t.state.record(sid, status=STALE, stale_for=by.id)
    take_back(t, "function", "update-code" if by is FUNCTION_CODE else "update-config")    # after the two, which stay stale for `by`
    return marked


def run_again_note(t: Twin, step_id: str) -> str:
    """What `status` adds to an action's line that the code update, or the configuration update, took back."""
    entry = t.state.data["steps"].get(step_id, {})
    if entry.get("status") == STALE and entry.get("stale_for") == FUNCTION_CODE.id:
        return "; the function's code was replaced in place since its last run: `twinctl apply %s` runs it again" % step_id
    if entry.get("status") == STALE and entry.get("stale_for") == FUNCTION_CONFIG.id:
        return "; the function's configuration was updated in place since its last run: `twinctl apply %s` runs it again" % step_id
    return ""


def settle_update(t: Twin) -> int:
    """THE RECORD OF A CODE UPDATE, SETTLED BY THE FUNCTION'S CODE AS IT IS READ. Its CodeSha256 the new zip's: the update went
    through, the state records that zip as the function's input and the code update, function-status and the dry trip need to
    run again, and what stood on the old code is taken back (run_again()). The zip it was made from: the update did not replace
    the code, and the function is recorded as before. Neither, or no function: refused, and the record stays `updating` (it is
    read by hand). Its LastUpdateStatus is read first, the field the update's wait judges: InProgress is refused
    (`update-in-progress`), the record stays `updating` and nothing is sent; Failed settles to the zip the function was made from,
    the previous code running whatever CodeSha256 says; Successful, or none, is judged by CodeSha256 as above. The three values and
    their meaning are from the service's documentation as remembered, not read from a live account. A read, never a retry."""
    entry = t.state.data["steps"].get("function", {})
    update = entry.get("update") if isinstance(entry.get("update"), dict) else {}
    old, new = update.get("from"), update.get("to")
    got = t.aws.read(R("lambda", "get-function", "--function-name", t.n.function), FUNCTION_CODE.id)
    code = _policy_of(got, "Configuration", "CodeSha256")
    last = _policy_of(got, "Configuration", "LastUpdateStatus")
    if last == "InProgress":
        refuse("update-in-progress", "the function's last update (its LastUpdateStatus) is InProgress: the record stays `updating`, nothing "
               "is sent, and `twinctl status` or `twinctl update-code function` reads it again once the service has finished")
    if last == "Failed":
        entry.pop("update", None)
        t.state.record("function", status="created")
        say("update-code function: read back, the function's last update (its LastUpdateStatus) is Failed: the previous code runs, "
            "whatever CodeSha256 says. The function is recorded as made from the zip it was made from, as before; nothing is "
            "retried, `twinctl status` reads the function as DIFFERS when the service reports the attempted code, and `twinctl "
            "update-code function` prints the render again.", err=True)
        return EXIT_REFUSED
    if code is not None and code == _sha_code(new):
        marked = run_again(t)                                       # first: a run cut here leaves `updating`, and settles again
        entry.pop("update", None)
        done = list(entry.get("code_updates") or []) + [{"from": old, "to": new, "render": update.get("render"), "at": now()}]
        t.state.record("function", status="created", inputs={"TWIN_BREAKER_ZIP": new}, code_updates=done)
        say("update-code function: read back, the function's code is the new zip (its CodeSha256 is that zip's sha256), and the state "
            "records that zip as the function's input. Recorded as needing to run again: %s. They run again before the twin is relied "
            "on: `twinctl apply function-status`, then `twinctl apply dry-trip`, then each record the line above took back, if it took "
            "any, each by its own approval; on a twin that is live the dry trip and each alarm test cut as a trip does, and `twinctl "
            "restore` gives the calls that make it live again." % (", ".join(marked) or "nothing (neither is on record as done)"))
        return EXIT_OK
    if code is not None and code == _sha_code(old):
        entry.pop("update", None)
        t.state.record("function", status="created")
        say("update-code function: read back, the function's code is still the zip it was made from: the update did not replace it. "
            "The function is recorded as made from that zip, as before; nothing is retried, and `twinctl update-code function` prints "
            "the render again.", err=True)
        return EXIT_REFUSED
    refuse("update-unsettled", "the function's code (its CodeSha256) is neither the zip it was made from nor the one the update sent, "
           "or the function is not found: the record stays `updating`, nothing is sent, and it is read by hand")


def cmd_update_code(t: Twin, approve: Optional[str]) -> int:
    """`update-code function` (FUNCTION_CODE): the function's code replaced in place, by its own printed render and approval, as
    `apply` runs a step. Every refusal comes before the first write; the update is on record before it is sent and stays there
    however it ended, and its record is settled by the code that is read (settle_update())."""
    t.step("function")
    if t.state.status("function") == "updating":
        require_caller(t)                                           # an earlier update is settled first, by a read, by its kind
        settle_function(t)
    if t.state.status("function") != "created":
        refuse("function-not-made", "the function's step is not recorded as made and proven (`twinctl status` says how it stands): its "
               "code is replaced only in a function that stands as rendered; nothing was sent")
    rd = t.render(FUNCTION_CODE)
    rd.render.write()
    calls = rd.built.creates + [call for _key, call in rd.built.reads]
    digest = render_hash(t, rd, "update-code", calls)
    if rd.render.unfit is not None:
        if approve is None:                                         # as `apply function`: printed, it says which it is; never shown
            show_render(t, rd, "update-code", calls, digest, note="  " + rd.render.unfit[1], go_on=False)
        refuse(*rd.render.unfit)
    old, new = recorded_input(t, "function", "TWIN_BREAKER_ZIP"), rd.render.inputs["TWIN_BREAKER_ZIP"]
    if new == old:
        refuse("nothing-to-update", "the zip at TWIN_BREAKER_ZIP is the one the function was made from (its sha256 is the one the state "
               "records): there is no other code to put there; nothing was sent")
    if not approved(t, FUNCTION_CODE.id, "update-code", digest, approve):
        show_render(t, rd, "update-code", calls, digest, note=UPDATE_NOTE, go_on=False)
        say("to go on, once the owner said yes to this: twinctl update-code function --approve %s:%s" % (FUNCTION_CODE.id, digest))
        note_approval(t, FUNCTION_CODE.id, "update-code", digest, "shown")
        return EXIT_SHOWN
    require_operator(t)                                             # the caller held to the operator role, then the runner armed
    note_approval(t, FUNCTION_CODE.id, "update-code", digest, "used")
    present, diffs = observe(t, t.render(t.step("function"), strict=False))
    if not present:
        refuse("function-not-found", "the function is not found in the account, and the state records it as made: nothing was sent")
    other = [d for d in diffs if d != CODE_DIFFERS]
    if other:
        for d in other:
            say("  - " + d, err=True)
        refuse("function-differs", "the function as it is read differs from its render in more than its code (above): its code is not "
               "replaced in a function that is not otherwise as rendered; nothing was sent")
    spend(t, FUNCTION_CODE.id, "update-code", digest)
    t.state.record("function", status="updating", update={"from": old, "to": new, "render": digest, "sent": []})
    for i, call in enumerate(rd.built.creates):
        # ON RECORD BEFORE IT IS SENT, AND IT STAYS THERE HOWEVER IT ENDED, as a create's: a reply that is lost does not say that
        # the code was not replaced, and an error does not say it either
        update = dict(t.state.data["steps"]["function"]["update"])
        t.state.record("function", update=dict(update, sent=list(update["sent"]) + [i]))
        try:
            reply = t.aws.run(call, FUNCTION_CODE.id)
        except TwinError as e:
            if e.name in OUTCOME_UNKNOWN:
                say("update-code function: call %d of %d was sent and how it ended is not known (%s). %s"
                    % (i + 1, len(rd.built.creates), e.name, UNSETTLED), err=True)
            raise
        if reply.rc != 0:                                           # not settled: never retried, never recorded as done
            say("update-code function: call %d of %d failed (%s %s: %s). %s" % (i + 1, len(rd.built.creates), call.service, call.op,
                                                                              reply.code, UNSETTLED), err=True)
            return EXIT_REFUSED
    return settle_update(t)


# --- update-config: the function's time-out and environment replaced in place

CONFIG_NOTE = ("  this replaces the function's time-out and environment alone, with its render for the breaker's set: its code, name, role, "
               "memory, concurrency, policy and alarms are in no call of it. Before it the function is read and held to its render in "
               "everything but those two; the breaker role is read and must allow every certificate, client and policy of the set; after "
               "it the two are read back. It needs %s on the function in the operator role: the role's render holds it while a fleet car's "
               "steps, the pull steps or the orders' shadow's are in the table or a configuration update is on record, and the role is "
               "changed by the owner, by hand (IAM)" % CONFIG_ACTION)
UNSETTLED_CONFIG = ("The state records the function as `updating`, with the call on record: nothing is retried. `twinctl status` or `twinctl "
                    "update-config function` reads the function's time-out and environment and settles the record by the hashes it recorded.")
FAILED_WORD = " (the service reports the last update Failed; the time-out and environment as read decide, and the word changes nothing)"


def config_hash(timeout: Any, variables: Any) -> str:
    """The sha256 of the canonical form of a function's Timeout and Environment.Variables: what a configuration update's record holds
    in their place. The variables carry the account's and the things' names, and are never recorded or printed."""
    return hashlib.sha256(json.dumps({"Timeout": timeout, "Variables": variables}, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def settle_function(t: Twin) -> int:
    """THE FUNCTION'S `updating` RECORD SETTLED BY ITS KIND: a record with no kind (one written before records had kinds) or
    "code" by settle_update(); "config" by settle_config(). Every settler (`status`, `update-code`, `update-config`) comes here."""
    update = t.state.data["steps"].get("function", {}).get("update")
    if isinstance(update, dict) and update.get("kind") == "config":
        return settle_config(t)
    return settle_update(t)


def settle_config(t: Twin) -> int:
    """THE RECORD OF A CONFIGURATION UPDATE, SETTLED BY THE FUNCTION'S OWN FIELDS AS THEY ARE READ. LastUpdateStatus
    InProgress is refused (`update-in-progress`), the record stays `updating` and nothing is sent. Otherwise the hash of Timeout and
    Environment.Variables as read decides, against the RECORDED hashes and never against the render as it is now: `to`, updated,
    recorded in config_updates, and run_again() runs; `from`, not updated, the record cleared; neither, unsettled
    (`update-unsettled`), the record stays `updating` and it is read by hand. Failed adds a word and never overrides the fields:
    what the service holds after a failed update is not established, and a failed update that left the new values must still run
    run_again(). The values and their meaning are from the documentation as remembered, not read from a live account."""
    entry = t.state.data["steps"].get("function", {})
    update = entry.get("update") if isinstance(entry.get("update"), dict) else {}
    got = t.aws.read(R("lambda", "get-function", "--function-name", t.n.function), FUNCTION_CONFIG.id)
    c = _policy_of(got, "Configuration")
    last = _policy_of(got, "Configuration", "LastUpdateStatus")
    if last == "InProgress":
        refuse("update-in-progress", "the function's last update (its LastUpdateStatus) is InProgress: the record stays `updating`, nothing "
               "is sent, and `twinctl status` or `twinctl update-config function` reads it again once the service has finished")
    failed = FAILED_WORD if last == "Failed" else ""
    read = config_hash(c.get("Timeout"), _policy_of(c, "Environment", "Variables")) if isinstance(c, dict) else None
    if read is not None and read == update.get("to"):
        marked = run_again(t, FUNCTION_CONFIG)                      # first, as settle_update() does
        entry.pop("update", None)
        done = list(entry.get("config_updates") or []) + [{"from": update.get("from"), "to": update.get("to"), "render": update.get("render"),
                                                            "at": now()}]
        t.state.record("function", status="created", config_updates=done)
        say("update-config function: read back, the function's time-out and environment are the ones the update sent (by the hash the "
            "state recorded)%s. Recorded as needing to run again: %s. They run again before the twin is relied on: `twinctl apply "
            "function-status`, then `twinctl apply dry-trip`, then each record the line above took back, each by its own approval; on a "
            "twin that is live the dry trip and each alarm test cut as a trip does, and `twinctl restore` gives the calls that make it "
            "live again." % (failed, ", ".join(marked) or "nothing (neither is on record as done)"))
        return EXIT_OK
    if read is not None and read == update.get("from"):
        entry.pop("update", None)
        t.state.record("function", status="created")
        say("update-config function: read back, the function's time-out and environment are still the ones it had before (by the hash the "
            "state recorded)%s: the update did not replace them. Nothing is retried, and `twinctl update-config function` prints the render "
            "again." % failed, err=True)
        return EXIT_REFUSED
    refuse("update-unsettled", "the function's time-out and environment are neither the ones it had nor the ones the update sent (by the "
           "hashes the state recorded), or the function is not found%s: the record stays `updating`, nothing is sent, and it is read by "
           "hand" % failed)


def cmd_update_config(t: Twin, approve: Optional[str]) -> int:
    """`update-config function` (FUNCTION_CONFIG): the function's time-out and environment replaced in place by its render for
    the breaker's set, by its own printed render and approval. Every refusal comes before the first write; the update is on record
    before it is sent, never retried, and settled by the fields that are read (settle_config())."""
    t.step("function")
    if t.state.status("function") == "updating":
        require_caller(t)                                           # an earlier update is settled first, by a read, by its kind
        settle_function(t)
    if t.state.status("function") != "created":
        refuse("function-not-made", "the function's step is not recorded as made and proven (`twinctl status` says how it stands): its "
               "configuration is replaced only in a function that stands as rendered; nothing was sent")
    if code_update_due(t.state):
        refuse("code-first", CODE_FIRST + ". The configuration that names the set goes after it: a code before it may not read its form")
    cars = fleet_set(t)
    for k in cars:
        if t.state.status("fleet-attachments-%d" % k) != "created":
            refuse("step-needs", "the step fleet-attachments-%d is not recorded as made and proven, and car %d is in the breaker's set" % (k, k))
    rd = t.render(FUNCTION_CONFIG)
    rd.render.write()
    if rd.render.provisional:
        refuse("render-provisional", "this render stands on a value the state does not hold (%s): nothing is printed to approve"
               % ", ".join(sorted(rd.render.provisional)))
    calls = rd.built.creates + [call for _key, call in rd.built.reads]
    digest = render_hash(t, rd, "update-config", calls)
    if not approved(t, FUNCTION_CONFIG.id, "update-config", digest, approve):
        show_render(t, rd, "update-config", calls, digest, note=CONFIG_NOTE, go_on=False)
        say("to go on, once the owner said yes to this: twinctl update-config function --approve %s:%s" % (FUNCTION_CONFIG.id, digest))
        note_approval(t, FUNCTION_CONFIG.id, "update-config", digest, "shown")
        return EXIT_SHOWN
    require_operator(t)                                             # the caller held to the operator role, then the runner armed
    note_approval(t, FUNCTION_CONFIG.id, "update-config", digest, "used")
    frd = t.render(t.step("function"), strict=False)
    got = {key: t.aws.read(call, FUNCTION_CONFIG.id) for key, call in frd.built.reads}
    c = _policy_of(got.get("function"), "Configuration")
    if not isinstance(c, dict):
        refuse("function-not-found", "the function is not found in the account, and the state records it as made: nothing was sent")
    timeout, variables = function_timeout(1 + len(cars)), rd.render.obj("function-environment")["Variables"]
    # HELD TO ITS RENDER IN EVERYTHING BUT THE TWO: the read with the render's time-out and environment in their place is judged whole
    fixed = dict(got, function=dict(got["function"], Configuration=dict(c, Timeout=timeout, Environment={"Variables": variables})))
    _present, other = _j_function(t, frd.render, fixed)
    if other:
        for d in other:
            say("  - " + d, err=True)
        refuse("function-differs", "the function as it is read differs from its render in more than its time-out and environment (above): "
               "they are not replaced in a function that is not otherwise as rendered; nothing was sent")
    old, new = config_hash(c.get("Timeout"), _policy_of(c, "Environment", "Variables")), config_hash(timeout, variables)
    if old == new:
        refuse("nothing-to-update", "the function's time-out and environment, as read, are its render for the breaker's set already: there "
               "is nothing to put there; nothing was sent")
    active = active_fleet_certificates(t)
    if active:
        refuse("fleet-active-standing", "%d fleet certificate(s) read ACTIVE (car %s): the breaker's configuration does not change under one. "
               "`twinctl apply fleet-inactive-%d` first; nothing was sent" % (len(active), ", ".join(str(j) for j in active), active[0]))
    if not role_allows_set(t, cars):
        refuse("breaker-role-short", "the breaker role, as read, does not allow every certificate, client and policy of the set as rendered: "
               "the function would name a car its role refuses calls on. The owner makes the role from its render (`twinctl apply "
               "breaker-role` prints it and reads it), then this runs; nothing was sent")
    spend(t, FUNCTION_CONFIG.id, "update-config", digest)
    t.state.record("function", status="updating", update={"kind": "config", "from": old, "to": new, "render": digest, "sent": []})
    for i, call in enumerate(rd.built.creates):
        # ON RECORD BEFORE IT IS SENT, AND IT STAYS THERE HOWEVER IT ENDED, as the code update's
        update = dict(t.state.data["steps"]["function"]["update"])
        t.state.record("function", update=dict(update, sent=list(update["sent"]) + [i]))
        try:
            reply = t.aws.run(call, FUNCTION_CONFIG.id)
        except TwinError as e:
            if e.name in OUTCOME_UNKNOWN:
                say("update-config function: call %d of %d was sent and how it ended is not known (%s). %s"
                    % (i + 1, len(rd.built.creates), e.name, UNSETTLED_CONFIG), err=True)
            raise
        if reply.rc != 0:                                           # not settled: never retried, never recorded as done
            say("update-config function: call %d of %d failed (%s %s: %s). %s" % (i + 1, len(rd.built.creates), call.service, call.op,
                                                                                reply.code, UNSETTLED_CONFIG), err=True)
            return EXIT_REFUSED
    return settle_config(t)


# The steps whose alarms take new thresholds in place, each with the template its alarms are in (row 19's goes with `alarms`)
ALARM_DOCS = {"alarms": "alarms", "rule-count-alarm": "alarm-rule-count", "cost-alarms": "alarms-cost", "pull-alarm": "alarm-pulls"}
UPDATED_ALARMS = ("alarms", "cost-alarms", "pull-alarm")


def cmd_update_alarms(t: Twin, approve: Optional[str], step_id: str = "alarms") -> int:
    """`update-alarms [STEP]`: a step's alarms take their render's thresholds in place: the breaker alarms, row 19's while it stands, the
    thresholds file's; cost-alarms and pull-alarm this file's (MATH_ALARMS). The step's own create call writes over an alarm of its name
    and leaves its state (the API reference, PutMetricAlarm); it is sent only for an alarm that differs in its threshold and in nothing
    else, so that no other change comes in by this door."""
    if t.n.rehearsal:
        refuse("not-in-a-rehearsal", "the rehearsal's alarm carries no threshold of the file: nothing was sent")
    steps = counted_alarm_steps(t) if step_id == "alarms" else [step_id]
    for step in steps:
        if t.state.status(step) not in ("created", "unverified"):
            refuse("alarms-not-made", "the step %s is not recorded as made: `twinctl apply %s` makes it; nothing was sent" % (step, step))
    rds = [t.render(t.step(step)) for step in steps]
    puts = [[c for c in rd.built.creates if c.op == "put-metric-alarm"] for rd in rds]        # never a statement of the function's policy again
    digest = ""
    for rd, calls in zip(rds, puts):                                # one approval over all of them: each hash holds the one before it
        rd.render.write()
        digest = render_hash(t, rd, "update-alarms", calls, extra=digest or None)
    if not approved(t, step_id, "update-alarms", digest, approve):
        for rd, calls in zip(rds, puts):
            show_render(t, rd, "update-alarms", calls, digest, note="  only an alarm whose threshold differs from its render is sent", go_on=False)
        say("to go on, once the owner said yes to this: twinctl update-alarms %s--approve %s:%s"
            % ("" if step_id == "alarms" else step_id + " ", step_id, digest))
        note_approval(t, step_id, "update-alarms", digest, "shown")
        return EXIT_SHOWN
    require_operator(t)
    note_approval(t, step_id, "update-alarms", digest, "used")
    found: Dict[str, Any] = {}
    wanted, due = [], []
    for rd, calls in zip(rds, puts):
        found.update({a.get("AlarmName"): a for a in (t.aws.read(rd.built.reads[0][1], rd.step.id) or {}).get("MetricAlarms", [])})
        wanted += [(rd.step.id, a, call) for a, call in zip(rd.render.obj(ALARM_DOCS[rd.step.id]), calls)]
    for step, a, call in wanted:
        have = found.get(a["AlarmName"])
        if have is None:
            refuse("alarms-not-found", "the alarm %s is not there: nothing was sent" % a["Key"])
        same = {k: v for k, v in a.items() if k not in ("Key", "AlarmActions", "Threshold")}
        if not subset(same, have) or sorted(have.get("AlarmActions", [])) != sorted(a["AlarmActions"]):
            refuse("alarm-differs", "the alarm %s differs from its render in more than its threshold: nothing was sent" % a["Key"])
        if have.get("StateValue") == "ALARM":
            refuse("breaker-not-armed", "the alarm %s is in ALARM: its cause is understood and it is OK again first; nothing was sent" % a["Key"])
        if have.get("Threshold") != a["Threshold"]:
            due.append((step, a["Key"], call))
    if due:
        spend(t, step_id, "update-alarms", digest)
        for step in sorted({s for s, _k, _c in due}):
            t.state.record(step, status="unverified")               # until all are read back: a call that fails leaves two files' numbers
    for step, key, call in due:
        reply = t.aws.run(call, step)
        if reply.rc != 0:
            say("update-alarms: the alarm %s was not updated (%s): `twinctl update-alarms` prints the calls again and sends what is left; until "
                "then each alarm goes on with the threshold it has" % (key, reply.code), err=True)
            return EXIT_REFUSED
    diffs = [d for rd in rds for d in observe(t, rd)[1]]
    if diffs:
        for d in diffs:
            say("  - " + d, err=True)
        say("update-alarms: what is read back is not the render (above)", err=True)
        return EXIT_REFUSED
    for rd in rds:
        t.state.record(rd.step.id, status="created", render=render_hash(t, rd, "apply", rd.built.creates))
    say("update-alarms: %s; read back, as rendered; recorded."
        % ("updated " + ", ".join(k for _s, k, _c in due) if due else "no threshold differed, nothing was sent"))
    return EXIT_OK


# --- update-policy: a device policy's new text on a twin that stands

DEVICE_POLICY_STEPS: Tuple[str, ...] = ("policy",) + tuple("fleet-policy-%d" % k for k in FLEET_CARS) + tuple(
    wish_steps(car)[0] for car in (0,) + FLEET_CARS)
POLICY_DIFFERS = "its document is not the render"
VERSION_NOTE = ("  the certificate, its attachments and its connection are in no call of this. The service takes a changed policy up after some "
                "minutes, and a condition on the connection is judged at the next connect. The version that was the default is kept: once the "
                "device has connected again, published and taken an order, `twinctl update-policy %s --done` deletes it; if it cannot, "
                "`twinctl update-policy %s --back` makes it the default again. A rehearsal set made from the same render goes first")


def cmd_update_policy(t: Twin, step_id: str, back: bool, done: bool, approve: Optional[str]) -> int:
    """`update-policy STEP [--back | --done]`: a policy a device's certificate carries takes its render as a new default version, in place;
    `--back` makes the version before it the default again and deletes the new one; `--done` deletes the one before. Each is printed and
    run by its own approval. The two version ids stand in the step's record (`versions`) from before the first call until `--back` or
    `--done` ended, and while they do the step takes no other version and no teardown."""
    if t.state.status(step_id) not in ("created", "unverified"):
        refuse("policy-not-made", "the step %s is not recorded as made: `twinctl apply %s` makes it; nothing was sent" % (step_id, step_id))
    rd = t.render(t.step(step_id))
    rd.render.write()
    policy = _option(rd.built.creates[0], "--policy-name") or ""
    document = "device-wish-policy" if step_id in WISH_STEPS else "device-policy"
    require_caller(t)
    read = t.aws.read(R("iot", "get-policy", "--policy-name", policy), step_id)
    if read is None:
        refuse("policy-not-found", "the policy is not found in the account, and the state records it as made: nothing was sent")
    default = str(read.get("defaultVersionId") or "")
    same = canon_policy(read.get("policyDocument")) == canon_policy(rd.render.obj(document))
    if not re.fullmatch(r"[0-9]{1,6}", default):
        refuse("policy-unreadable", "the reply names no default version: nothing was sent")
    versions = t.state.data["steps"][step_id].get("versions")
    if isinstance(versions, dict) and not versions.get("to"):       # a call whose reply was lost, or that failed: the policy itself says it
        if default != versions.get("from"):
            versions = {"from": versions.get("from"), "to": default}
            t.state.record(step_id, versions=versions)
        else:
            versions = None
            _drop_versions(t, step_id)
    if not (back or done):
        if versions:
            refuse("policy-version-standing", "a new version stands and the one before it is kept: `--done` or `--back` ends that first; "
                   "nothing was sent")
        if same:
            refuse("nothing-to-update", "the policy's document, as read, is its render: nothing was sent")
        calls, mode, flag = policy_new(policy, rd.render.url(document)), "update-policy", ""
    else:
        if not versions:
            refuse("no-policy-version", "the state records no new version of this policy: there is none to keep or to take back; nothing was sent")
        old, new = str(versions["from"]), str(versions["to"])
        if done and (default != new or not same):
            refuse("policy-differs", "the policy's default is not the new version with the render's document: the one before it is not deleted; "
                   "nothing was sent")
        calls = policy_done(policy, old) if done else policy_back(policy, old, new)
        mode, flag = ("update-policy-done", " --done") if done else ("update-policy-back", " --back")
    digest = render_hash(t, rd, mode, calls)
    if not approved(t, step_id, mode, digest, approve):
        show_render(t, rd, mode, calls, digest, note="" if back or done else VERSION_NOTE % (step_id, step_id), go_on=False)
        say("to go on, once the owner said yes to this: twinctl update-policy %s%s --approve %s:%s" % (step_id, flag, step_id, digest))
        note_approval(t, step_id, mode, digest, "shown")
        return EXIT_SHOWN
    require_operator(t)
    note_approval(t, step_id, mode, digest, "used")
    spend(t, step_id, mode, digest)
    if not (back or done):
        t.state.record(step_id, versions={"from": default, "to": None})      # before it is sent: a lost reply is settled by the next read
    for i, call in enumerate(calls):
        reply = t.aws.run(call, step_id)
        if reply.rc != 0 and not (call.op == "delete-policy-version" and t.aws.gone(call, reply, step_id)):
            say("update-policy %s: call %d of %d failed (%s): `twinctl update-policy %s%s` reads the policy and goes on from what stands"
                % (step_id, i + 1, len(calls), reply.code, step_id, flag), err=True)
            return EXIT_REFUSED
    read = t.aws.read(R("iot", "get-policy", "--policy-name", policy), step_id) or {}
    same = canon_policy(read.get("policyDocument")) == canon_policy(rd.render.obj(document))
    if back:
        if str(read.get("defaultVersionId")) != old:
            say("update-policy %s: the version before is not read as the default" % step_id, err=True)
            return EXIT_REFUSED
        _drop_versions(t, step_id)
        say("update-policy %s: read back, the version before is the default again and the new one is deleted. The policy is not its render, "
            "and `status` says so." % step_id)
        return EXIT_OK
    if not same:
        say("update-policy %s: what is read back is not the render" % step_id, err=True)
        return EXIT_REFUSED
    if done:
        _drop_versions(t, step_id)
        say("update-policy %s: the version before is deleted; the policy reads as rendered; recorded." % step_id)
        return EXIT_OK
    t.state.record(step_id, status="created", render=render_hash(t, rd, "apply", rd.built.creates),
                   versions={"from": default, "to": str(read.get("defaultVersionId"))})
    say("update-policy %s: read back, the new version is the default and is the render; recorded. The version before is kept until `--done`."
        % step_id)
    return EXIT_OK


def _drop_versions(t: Twin, step_id: str) -> None:
    t.state.data["steps"][step_id].pop("versions", None)
    t.state.save()


def version_unsettled(t: Twin, step_id: str) -> bool:
    """An update-policy that was sent and whose new version no read has shown: it failed, or its reply was lost."""
    versions = t.state.data["steps"].get(step_id, {}).get("versions")
    return isinstance(versions, dict) and not versions.get("to")


# --- update-rule: the storage rule's new SQL on a twin that stands

RULE_NOTE = ("  the SQL as read:     %s\n  the SQL it will have: %s\n  nothing else of the rule differs. The payload holds the rule disabled, so "
             "the call is sent only inside a planned cut: after the dry trip, before the alarm tests and `restore`. The SQL as read is kept: "
             "`twinctl update-rule --back` puts it back, inside a cut too")


def cmd_update_rule(t: Twin, back: bool, approve: Optional[str]) -> int:
    """`update-rule [--back]`: the telemetry rule takes its render's SQL in place, or with `--back` the SQL it had before. The service
    replaces a rule whole, and the payload sent here holds it disabled: sent to a live twin it would end the storing. So it is sent only
    while the twin reads as cut, after a dry trip that stands. What differs in more than the SQL is refused, so that no other change
    comes in by this door. The former SQL is in the step's record (`sql_before`) from before the call until `--back` ended."""
    rd = t.render(t.step("rule"))
    if t.state.status("rule") not in ("created", "unverified"):
        refuse("rule-not-made", "the step rule is not recorded as made: `twinctl apply rule` makes it; nothing was sent")
    require_caller(t)
    want = rd.render.obj("rule-payload")

    def read_sql() -> str:
        rule = _policy_of(t.aws.read(rd.built.reads[0][1], "rule"), "rule")
        if not isinstance(rule, dict):
            refuse("rule-not-found", "the rule is not found in the account, and the state records it as made: nothing was sent")
        rest = {k: v for k, v in want.items() if k not in ("sql", "ruleDisabled")}
        if not subset(rest, rule) or rule.get("errorAction") or not isinstance(rule.get("sql"), str):
            refuse("rule-differs", "the rule differs from its render in more than its SQL (its version, its one action, or an error action): "
                   "nothing was sent")
        return str(rule["sql"])

    have, before = read_sql(), t.state.data["steps"]["rule"].get("sql_before")
    if back and not isinstance(before, str):
        refuse("no-rule-before", "the state records no former SQL of this rule: there is none to put back; nothing was sent")
    sql, mode, flag = (str(before), "update-rule-back", " --back") if back else (want["sql"], "update-rule", "")
    if have == sql:
        if t.state.status("rule") == "unverified":                  # a call that went through and whose reply, or read-back, was lost
            return _rule_taken(t, rd, back)
        refuse("nothing-to-update", "the rule's SQL, as read, is the one asked for: nothing was sent")
    document = "rule-payload-before" if back else "rule-payload"
    if back:
        rd.render.put(document, dict(want, sql=sql))
    rd.render.write()
    calls = rule_replace(t.n.rule, rd.render.url(document))
    digest = render_hash(t, rd, mode, calls, extra=have)            # what it replaces is part of what is approved
    if not approved(t, "rule", mode, digest, approve):
        show_render(t, rd, mode, calls, digest, note=RULE_NOTE % (have, sql), go_on=False)
        say("to go on, once the owner said yes to this: twinctl update-rule%s --approve rule:%s" % (flag, digest))
        note_approval(t, "rule", mode, digest, "shown")
        return EXIT_SHOWN
    require_operator(t)
    if t.state.status("dry-trip") != "done":
        refuse("not-in-a-planned-cut", "no dry trip of the function as it stands is on record: a planned cut begins with `twinctl apply "
               "dry-trip`; nothing was sent")
    if not twin_read_cut(t):
        refuse("not-in-a-planned-cut", "the twin is not read as cut (the rule enabled, or a certificate not INACTIVE), and this call would "
               "leave its rule disabled: nothing was sent")
    block = None if back else alarms_block(t)
    if block:
        refuse("not-in-a-planned-cut", block + ". A cut that an alarm made is understood and over first; nothing was sent")
    note_approval(t, "rule", mode, digest, "used")
    spend(t, "rule", mode, digest)
    kept = {} if back else {"sql_before": have}
    t.state.record("rule", status="unverified", **kept)             # before it is sent: a lost reply is settled by the next read
    reply = t.aws.run(calls[0], "rule")
    if reply.rc != 0:
        say("update-rule: the call failed (%s), or its reply was lost: `twinctl update-rule%s` reads the rule and goes on from what stands. The "
            "twin stays cut until then" % (reply.code, flag), err=True)
        return EXIT_REFUSED
    if read_sql() != sql:
        say("update-rule: the SQL that is read back is not the one sent: `twinctl update-rule%s` reads it again" % flag, err=True)
        return EXIT_REFUSED
    return _rule_taken(t, rd, back)


def _rule_taken(t: Twin, rd: Rendered, back: bool) -> int:
    """The SQL asked for was read back: the record says so."""
    if not back:
        t.state.record("rule", status="created", render=render_hash(t, rd, "apply", rd.built.creates))
        say("update-rule: read back, the rule has its render's SQL; recorded. A rule replaced so is disabled until `restore`'s calls. The "
            "former SQL is kept for `--back`.")
        return EXIT_OK
    t.state.data["steps"]["rule"].pop("sql_before", None)
    t.state.record("rule", status="created")
    say("update-rule: read back, the rule has its former SQL; recorded. It is not its render, and `status` says so.")
    return EXIT_OK


WRITE_WORD = re.compile(r"ok|answered(?::[A-Za-z][A-Za-z0-9]{0,63})?|refused|failed|not-attempted|no-client-connected|unavailable")
WRITES_LISTED = 16                              # more certificates or client ids than this in a record are not printed one by one


def trip_facts(payload: Path, what: str) -> str:
    """Row 17a: what the function's own record of a trip says each of its WRITES was answered, from the payload's file.
    The dry trip is where each API first shows what it answers when its work is already done, and the function counts a
    write the service ANSWERED WITH AN ERROR as done when its read-back shows the cut: such a write was `done` unseen,
    its word standing in the state directory's replies only. Printed only in the form a write
    word has (ok | answered | answered:<a code in a code's form> | refused | failed | not-attempted | no-client-connected
    | unavailable), with counts: anything else in a word's place is said, and nothing of the record is printed."""
    unread = "%s: the record does not hold its write words in their form: it is read by hand, in the state directory's replies" % what
    try:
        record = json.loads(payload.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return unread
    if not isinstance(record, dict) or record.get("mode") not in ("trip", "pull-trip"):
        return unread
    cut = record["mode"] == "trip"
    rule, certs, clients = (record.get("rule"), record.get("certificates"), record.get("connections")) if cut else ({}, [], [])
    pull = record.get("pull") if not cut or "pull" in record else None
    if not isinstance(rule, dict) or not isinstance(certs, list) or not isinstance(clients, list) or not (pull is None or isinstance(pull, dict)) \
            or (pull is None and not cut) or len(certs) > WRITES_LISTED or len(clients) > WRITES_LISTED \
            or not all(isinstance(x, dict) for x in certs + clients):
        return unread
    further = [c.get("more", []) for c in certs]
    if not all(isinstance(m, list) and len(m) <= WRITES_LISTED and all(isinstance(x, dict) for x in m) for m in further):
        return unread
    words = [rule.get("write")] * cut + [c.get(k) for c in certs for k in ("write", "detach")] + [c.get("write") for c in clients]
    words += [x.get("detach") for m in further for x in m] + ([pull.get("write")] if pull is not None else [])
    if not all(isinstance(w, str) and WRITE_WORD.fullmatch(w) for w in words):
        return unread
    parts = ["the rule's disable %s" % rule["write"]] if cut else []
    parts += ["certificate %d of %d: deactivate %s, detach %s" % (i + 1, len(certs), c["write"], ", ".join([c["detach"]] + [x["detach"] for x in m]))
              for i, (c, m) in enumerate(zip(certs, further))]
    parts += ["connection %d of %d: %s" % (i + 1, len(clients), c["write"]) for i, c in enumerate(clients)]
    parts += ["the pull certificate: deactivate %s" % pull["write"]] if pull is not None else []
    said = "%s: the function's record of its writes: %s" % (what, "; ".join(parts))
    if any(str(w).startswith("answered") for w in words):
        said += (". A write the service ANSWERED WITH AN ERROR counts as done when its read-back shows the cut: read above which one, and "
                 "its code and HTTP status in the function's log, before go-live")
    return said


def status_facts(payload: Path) -> str:
    """Row 13: the two facts of the function's own status record, from the payload's file: the runtime's boto3 and
    whether its data-plane client has DeleteConnection. Printed only in the form they have (a version of digits and
    dots, a true or a false): anything else in their place is said, and nothing of it is printed."""
    try:
        record = json.loads(payload.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        record = None
    version, has = (record.get("boto3"), record.get("has_delete_connection")) if isinstance(record, dict) else (None, None)
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]{1,4}(?:\.[0-9]{1,4}){1,3}", version) or not isinstance(has, bool):
        return "function-status: the record does not hold the two facts in their form: it is read by hand, in the state directory's replies"
    return ("function-status: the runtime's boto3 is %s; its data-plane client has DeleteConnection: %s"
            % (version, "yes" if has else "NO (the trip's third step is unavailable in this runtime; the other three cut all the same)"))


def invoke_verdict(reply: Any) -> Optional[str]:
    """Why an invoke's reply is not a clean run of the function, or None."""
    if not isinstance(reply, dict) or reply.get("StatusCode") != 200 or reply.get("FunctionError"):
        return "the function did not run to its end (its record is in the state directory)"
    return None


# What `apply function-status` adds for the function-status reading. The function counts its time for one address per endpoint
# name, its connect time-out is per address, and how many addresses the two names resolve to is first seen where the
# account is met. No name stands in the sentence.
ADDRESSES_NOTE = ("function-status: for the function-status reading: how many addresses the names of the function's two endpoints resolve to (the "
                  "control plane's and the data plane's, in this region; `getent ahosts` on this machine, which is not the runtime's "
                  "resolver). The function's connect time-out is per address, and its time is counted for the number its docstring "
                  "names (breaker.py, THE TIME IT HAS): against an endpoint that is silent on more, the runtime ends it before its "
                  "later steps.")
ERROR_KIND = re.compile(r"[A-Za-z][A-Za-z0-9_.]{0,63}")                # the form an error's kind has: a class's name, with the runtime's dots
OWN_ERROR = "BreakerError"                                              # the function's own: raised at its end, when a step or a read failed
OWN_MESSAGE_MAX = 4096                                                  # a longer message is none the function writes for a twin it can act on


def _form(text: str) -> "re.Pattern[str]":
    """One sentence form of the function's as a pattern: its words as they are, <n> a count of one to three ASCII digits,
    <why> one of the two words a call's failure has, <answered> those and the third a connection's delete can have."""
    why = "(?:was refused as not authorised|got no answer)"
    return re.compile(re.escape(text).replace("<n>", "[0-9]{1,3}").replace("<why>", why)
                      .replace("<answered>", why[:-1] + "|was answered with an error)"))


# THE FUNCTION'S OWN SENTENCE FORMS: every sentence sdv/cloud/breaker/breaker.py can append to a BreakerError's message
# (_Inputs.failures and _assemble), written out here as the write words are (WRITE_WORD), and held equal to that file's
# source by tests/test_sdv_cloud.py. A message is printed only when each of its clauses is one of these, whole: they
# hold counts and fixed words, and nothing of the function's environment can be in them.
OWN_CLAUSES: Tuple["re.Pattern[str]", ...] = tuple(_form(text) for text in (
    "TWIN_RULE is not set",
    "TWIN_POLICY is not set",
    "TWIN_CLIENT_IDS is not set",
    "TWIN_CLIENT_IDS names <n> client ids, more than the <n> the function's time is counted for",
    "TWIN_CERTIFICATE_ARNS names no certificate (<n> of its entries are no certificate's ARN)",
    "<n> of the entries of TWIN_CERTIFICATE_ARNS are no certificate's ARN",
    "TWIN_CERTIFICATE_ARNS names <n> certificates, more than the <n> the function's time is counted for",
    "the rule: its disable call <why>",
    "the rule's state could not be read",
    "the rule is not disabled",
    "certificate <n> of <n>: the call that deactivates it <why>",
    "certificate <n> of <n>: its state could not be read",
    "certificate <n> of <n> is not INACTIVE",
    "certificate <n> of <n>: the call that detaches the policy <why>",
    "certificate <n> of <n>: the policy is still attached",
    "the policy's targets could not be read",
    "client <n> of <n>: the call that deletes its connection <answered>",
    # the breaker's pairs (breaker.py's TWIN_POLICY); with one policy every sentence is the one-car twin's
    "an entry of TWIN_POLICY is empty",
    "TWIN_POLICY names <n> policies for <n> certificates",
    "TWIN_POLICY gives one certificate two policies",
    "TWIN_POLICY names <n> policies, more than the <n> the function's time is counted for",
    "policy <n> of <n>: its targets could not be read",
    # a certificate with a second policy, and the pull certificate, which has a variable and a cut of its own
    "certificate <n> of <n>: the call that detaches its policy <n> of <n> <why>",
    "certificate <n> of <n>: its policy <n> of <n> is still attached",
    "TWIN_PULL_CERTIFICATE_ARN is no certificate's ARN",
    "TWIN_PULL_CERTIFICATE_ARN is not set",
    "the pull certificate: the call that deactivates it <why>",
    "the pull certificate's state could not be read",
    "the pull certificate is not INACTIVE"))
OWN_HEAD = re.compile(r"the (?:trip|status|pull cut) did not complete: ([0-9]{1,3}) failure\(s\): ")
# The function's one sentence for an error no step names. Its slot is the error's class, by its name: the name of an error's
# class ends in Error or Exception, and no name the driver forms for the twin does (the rule's is the prefix and `_telemetry`).
OWN_STOPPED = re.compile(r"the breaker stopped on an error no step names \((?:[A-Za-z_][A-Za-z0-9_]{0,54})?(?:Error|Exception)\): "
                         r"look at the state by hand")


def own_message(text: Any) -> Optional[str]:
    """`text` when it is a message the function's own error can carry, else None: its one sentence for an error no step
    names (with a class's name in it), or its head with as many clauses as the head counts, EACH of them one of
    OWN_CLAUSES, whole. One clause outside the table and nothing of the message is printed: whatever else stood in it
    (a value of the function's environment, a control character) stays in the payload's file.

    In the one slot of the table that is neither a fixed word nor a count, the class's name in the sentence for an error
    no step names, the table holds the form the name of an error's class has (it ends in Error or Exception): the
    rule's name, which is an identifier too, is not taken there, and an error whose class is named otherwise is read by
    hand. Behind that form, a name of the twin that had that form is held back by the redactor, through which
    everything printed goes, and not by the table; the function itself only ever writes a class's name there."""
    if not isinstance(text, str) or not 0 < len(text) <= OWN_MESSAGE_MAX:
        return None
    if OWN_STOPPED.fullmatch(text):
        return text
    head = OWN_HEAD.match(text)
    if head is None:
        return None
    clauses = text[head.end():].split("; ")
    if len(clauses) != int(head.group(1)) or not all(any(form.fullmatch(clause) for form in OWN_CLAUSES) for clause in clauses):
        return None
    return text


def error_said(payload: Path, what: str) -> str:
    """What is printed of a FUNCTION ERROR's payload: the error's KIND, in the form a kind has and in no other, and the
    name of the file its message is read in. The function's own error (BreakerError) says in its message what failed,
    as states and counts; any other kind is the runtime's, or an error from before the handler's first line, and its
    message is not the function's contract. THE FUNCTION'S OWN MESSAGE IS PRINTED, AND ONLY IT: when the error's type
    is exactly the breaker's own and own_message() takes the message, every clause of it one of the function's own
    sentence forms. Any other type, and any message with one clause outside the table, stays the sentence that says
    where it is read by hand."""
    try:
        record = json.loads(payload.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        record = None
    kind = record.get("errorType") if isinstance(record, dict) else None
    if not isinstance(kind, str) or not ERROR_KIND.fullmatch(kind):
        return "%s: the function's error is read by hand, in the state directory's replies (%s)" % (what, payload.name)
    if kind == OWN_ERROR:
        message = own_message(record.get("errorMessage"))
        if message is not None:
            return "%s: the function's error is its own verdict (%s), and it says: %s (%s)" % (what, kind, message, payload.name)
    whose = ("its own kind, but its message is not in the function's own sentence forms" if kind == OWN_ERROR else
             "not the function's own verdict: the runtime's, or an error before its handler's first line")
    return ("%s: the function's error is of the kind %s (%s); the message is read by hand, in the state directory's replies (%s)"
            % (what, kind, whose, payload.name))


def trip_failed(t: Twin) -> None:
    """A MANUAL TRIP IS A RUN OF THE SAME INVOKE AS THE DRY TRIP'S. The alarm tests and go-live stand on "the dry trip ran
    to its end"; a `trip` that ended in a FUNCTION ERROR showed that the function, as it is now, does not, and left that
    record `done` (the case of run_failed(), reached through the other command that sends the
    same invoke). So it takes the dry trip's `done` back, with every record that stands on it, as a failed run of the
    action does. Only a function error does: an invoke the service refused says nothing of the function, and a trip
    that ran clean puts no record back (`trip` is no action, and nobody approved it as one). A state that could not be
    read knows no record, and is never written."""
    t.state.refresh()                                               # a dry trip that ended while this trip ran is on record there alone
    if t.state.status("dry-trip") != "done":
        return
    try:
        t.state.record("dry-trip", status=STALE, stale_for="trip")
    except OSError as e:                                            # the stop has run and its status is said: the record is all that is missing
        say("trip: the dry trip's record could not be taken back (%s): `twinctl apply dry-trip` runs again before a step that needs it"
            % type(e).__name__, err=True)
        return
    say("trip: the dry trip's record said that the function runs to its end: it is taken back. `twinctl apply dry-trip` runs to its "
        "end again before a step that needs it (the alarm tests, go-live).", err=True)
    take_back(t, "dry-trip", "trip")


# --- teardown

def teardown_order(t: Twin) -> List[Step]:
    return [s for s in reversed(t.steps) if s.kind not in ("action", "owner")]


def cmd_teardown(t: Twin, step_id: Optional[str], approve: Optional[str]) -> int:
    if step_id is None:
        say("teardown is the table in reverse, one approved step at a time:")
        for s in teardown_order(t):
            say("  %-22s row %-5s %-10s %s" % (s.id, s.row, t.state.status(s.id), s.title))
        say("then the owner removes the roles made by hand: %s"
            % ", ".join(s.id for s in reversed(t.steps) if s.kind == "owner" and s.id.endswith("-role")))
        kept = [s.id for s in t.steps if s.kind == "owner" and not s.id.endswith("-role") and s.id not in E3_STEPS]
        if kept:
            say("what was there before the twin and was adopted stays, and is the owner's: %s" % ", ".join(kept))
        made = [s.id for s in reversed(t.steps) if s.id in E3_STEPS]
        if made:                                                    # the owner made both from their render, and removes both
            say("and the owner removes by hand what the owner made from its render, in this order (twinctl deletes neither): %s; `twinctl "
                "verify-gone` then reads each as not found (the budget while the policy that reads it is still attached)" % ", ".join(made))
        return EXIT_OK
    step = t.step(step_id)
    if step.kind in ("action", "owner"):
        refuse("step-not-torn-down", "this step made nothing twinctl deletes (an action leaves no resource; the owner removes a role "
               "made by hand; what was adopted was there before the twin and stays)")
    rd = t.render(step, strict=False)                               # a teardown sends no create: no create-time input is needed
    rd.render.write()
    if step.kind == "empty":
        return teardown_objects(t, rd, approve)
    base = step.base or ("thing" if step.kind == "appears" else step.id)      # a fleet car's shadows stand on its own thing
    status = t.state.status(base)
    if status not in OURS + ("deleted",):                           # absent; or the record of a step that was only read (adopted)
        refuse("not-ours", "the state records nothing made for this step: nothing is deleted that was not made here")
    tracked = step.kind != "appears" or t.state.status(step.id) != "absent"
    if tracked and t.state.status(step.id) == "deleted":
        if not rd.built.reads:                                      # a certificate whose id the state does not hold: nothing was read
            say("teardown %s: recorded as deleted; it has no read (the state holds no id to read it by); nothing was sent." % step.id)
            return EXIT_OK
        require_caller(t)
        present, _diffs = observe(t, rd)
        if present:
            refuse("exists-not-ours", "the state records this step as deleted and something of it is found: it was not made here, and "
                   "is not deleted")
        say("teardown %s: recorded as deleted; read, not found; nothing was sent." % step.id)
        return EXIT_OK
    later = t.steps[t.steps.index(step) + 1:]
    standing = [s.id for s in later if s.kind in ("resource",) and t.state.status(s.id) in OURS]
    if step.id in WISH_STEPS:                                       # a car goes back alone: only what stands on this step goes first
        standing = [s for s in standing if step.id in needs_closure(t, s)]
    else:                                                           # and another car's wish steps do not hold this one
        standing = [s for s in standing if s not in WISH_STEPS or step.id in needs_closure(t, s)]
    if standing:
        refuse("teardown-order", "teardown is the table in reverse, and %d later step(s) still stand (%s): they go first"
               % (len(standing), ", ".join(standing)))
    if rd.render.provisional:
        # Whatever the render holds: a delete call on the placeholder is printed with its target masked, is answered "not
        # found", and was recorded as deleted while the real certificate kept its policy
        refuse("render-provisional", "this step's render stands on a value the state does not hold (%s): no delete call is printed or "
               "sent on a placeholder, and nothing is recorded as deleted. The state has lost what a reply gave it (a state.json "
               "put back from an older copy): `twinctl recover certificate` puts the id back from the reply in the state "
               "directory's replies" % ", ".join(sorted(rd.render.provisional)))
    if not rd.built.reads:
        # Nothing of this step can be read: the certificate, when the state holds no id of it. "Deleted; read back, not
        # found" would stand on no read at all.
        if rd.built.deletes or t.state.done(step.id) or t.state.sent(step.id):
            # The one read that can see what such a create made is the step's listing. Less the baseline, less the ids either
            # state knows: what is left is a resource no state can name. Nothing left: nothing of this step stands, and the
            # record is taken back on that read (the owner deleted by hand what a lost create had made, or it made nothing).
            require_caller(t)
            stray = unknown_names(t, step) if step.listing else 1       # a kind with no listing has no such read: refused
            if stray:
                refuse("nothing-to-read", "a create call of this step was sent, and the state holds no id of what it made (its reply "
                       "gave none, was lost, or was an error, which does not say that nothing was made). The account lists %d name(s) "
                       "of this kind that neither the baseline nor the state knows: twinctl can neither read nor delete what it has "
                       "no id of, and nothing is recorded as deleted. `twinctl recover %s` puts the id back when a reply in the state "
                       "directory's replies holds it; else what was made is deleted by hand (sdv/cloud/README.md says how), and this "
                       "teardown then takes the record back" % (stray, step.id))
            t.state.drop(step.id)
            say("teardown %s: a create call of it was sent and the state holds no id; the account's listing of this kind holds no name "
                "beyond the baseline and what the state knows, so nothing of it stands: the record is taken back, and nothing was "
                "sent that changes the account. This rests on ONE read of the listing, and whether a listing shows at once what "
                "was just made is not established: `twinctl apply %s` reads it again before it creates, and refuses a name nobody "
                "knows; `twinctl verify-gone` reads it too." % (step.id, step.id))
            return EXIT_OK
        # no call on the record at all: the run ended before its first create call was put there, so none was sent
        t.state.drop(step.id)
        say("teardown %s: no create call of it is on record as sent, and without an id it has nothing to read or to delete: "
            "the record is taken back, and nothing was sent. `twinctl verify-gone` lists what the account holds beyond the "
            "baseline." % step.id)
        return EXIT_OK
    if version_unsettled(t, step.id):
        refuse("policy-version-unsettled", "an `update-policy` of it was sent and no new version was read: `twinctl update-policy %s` reads the "
               "policy and settles the record first; nothing was sent" % step.id)
    if step.id in DEVICE_POLICY_STEPS and t.state.data["steps"].get(step.id, {}).get("versions"):
        refuse("policy-version-standing", "the policy holds a second version, and the service deletes no such policy: `twinctl update-policy %s "
               "--done` or `--back` first" % step.id)
    digest = render_hash(t, rd, "teardown", rd.built.deletes)
    if not approved(t, step.id, "teardown", digest, approve):
        show_render(t, rd, "teardown", rd.built.deletes, digest)
        note_approval(t, step.id, "teardown", digest, "shown")
        return EXIT_SHOWN
    require_operator(t)
    note_approval(t, step.id, "teardown", digest, "used")
    if step.ready is not None:
        why = step.ready(t, rd.render)
        if why:
            refuse("precondition", why)
    spend(t, step.id, "teardown", digest)
    if tracked:
        t.state.record(step.id, status="deleting")
        take_back(t, step.id, "teardown")                           # from the first delete call on, it is no longer what they stood on
        if step.changes_set:
            take_back_set(t, step.id, "teardown")                   # a car leaves the breaker's set
    for i, call in enumerate(rd.built.deletes):
        reply = t.aws.run(call, step.id)
        if reply.rc != 0 and not t.aws.gone(call, reply, step.id):
            say("teardown %s: call %d of %d failed (%s %s: %s). Nothing after it was sent; the step can be run again."
                % (step.id, i + 1, len(rd.built.deletes), call.service, call.op, reply.code), err=True)
            return EXIT_REFUSED
    present, _diffs = observe(t, rd)
    if present:
        say("teardown %s: the delete calls were accepted and something of it is still read (a delete that completes later, or one that "
            "did not take): `twinctl verify-gone %s` before anything is made again." % (step.id, step.id), err=True)
        return EXIT_REFUSED
    if tracked:
        record_deleted(t, step.id)
    say("teardown %s: deleted; read back, not found; recorded." % step.id)
    return EXIT_OK


def unknown_names(t: Twin, step: Step) -> int:
    """How many names the step's listing holds that neither the baseline nor either state knows. A listing that says it
    goes on, or that is refused, is a refusal of the read as everywhere."""
    call, names = listing_of(step.listing)
    known = set(need_baseline(t).get(step.listing, []))
    for state in (t.state, t.other_state()):
        known |= {x for fact, unconfirmed in CERT_FACTS.values() for x in (state.fact(fact), state.fact(unconfirmed)) if x}
    return len(set(names(t.aws.read(call, step.id) or {})) - known)


def record_deleted(t: Twin, step_id: str) -> None:
    """A step that was read and not found after its delete calls: recorded as deleted, with what goes with it."""
    t.state.data["steps"].get(step_id, {}).pop("sql_before", None)     # update-rule's: a rule made anew has no SQL before it
    t.state.record(step_id, status="deleted", done=[], sent=[])
    take_back(t, step_id, "teardown")
    if step_id in CERT_FACTS:
        t.state.forget(CERT_FACTS[step_id][1])                      # the id a refused reply gave: what it named is gone


def teardown_objects(t: Twin, rd: Rendered, approve: Optional[str]) -> int:
    """Emptying the bucket: permanent, so a step of its own, approved for exactly what is listed at that moment."""
    if t.state.status("bucket") == "deleted":
        say("teardown bucket-objects: the bucket is recorded as deleted; nothing was sent.")
        return EXIT_OK
    if t.state.status("bucket") not in OURS:
        refuse("not-ours", "the state does not record the bucket as made here: nothing in it is deleted")
    require_caller(t)                                               # the listing that is printed and approved is this account's
    keys = _objects(t)
    if not keys:
        say("teardown bucket-objects: the bucket %s; nothing is deleted." % ("is not there" if keys is None else "lists no object"))
        return EXIT_OK
    listed = hashlib.sha256("\n".join(keys).encode("utf-8")).hexdigest()
    digest = render_hash(t, rd, "teardown", [], {"objects": len(keys), "listing": listed})
    if not approved(t, rd.step.id, "teardown", digest, approve):
        say("teardown bucket-objects (row 1): %d object(s) are listed in the bucket. Deleting them is PERMANENT: the telemetry is gone "
            "for good. It is the owner's explicit yes, each time, for this listing." % len(keys))
        say("render sha256: %s" % digest)
        say("to go on, once the owner said yes to this: twinctl teardown bucket-objects --approve bucket-objects:%s" % digest)
        note_approval(t, rd.step.id, "teardown", digest, "shown")
        return EXIT_SHOWN
    require_operator(t)
    note_approval(t, rd.step.id, "teardown", digest, "used")
    spend(t, rd.step.id, "teardown", digest)
    for start in range(0, len(keys), 1000):
        name = "delete-%04d" % (start // 1000)
        rd.render.put(name, {"Objects": [{"Key": k} for k in keys[start:start + 1000]], "Quiet": True})
        rd.render.write()
        reply = t.aws.run(c_delete_objects(t, rd.render.url(name)), "bucket-objects")
        if reply.rc != 0 or (reply.obj or {}).get("Errors"):
            say("teardown bucket-objects: a batch was refused (%s); the step can be run again, with a new approval for what is then "
                "listed." % (reply.code or "errors in the reply"), err=True)
            return EXIT_REFUSED
    left = _objects(t)
    if left:
        say("teardown bucket-objects: %d object(s) are still listed." % len(left), err=True)
        return EXIT_REFUSED
    say("teardown bucket-objects: %d object(s) deleted; the bucket lists none." % len(keys))
    return EXIT_OK


# --- the read-only commands

def cmd_baseline(t: Twin, again: bool) -> int:
    """One baseline serves the twin's state and the rehearsal's: it is taken while NEITHER records a step as made, or
    the names of the set that stands would be in it and its `verify-gone` could no longer see them as leftovers."""
    path = t.top / "baseline.json"
    made = t.standing()
    if made:
        refuse("baseline-too-late", "%d step(s) are recorded as made, in the twin's state or the rehearsal's: a baseline is what the "
               "listings return BEFORE the first create" % len(made))
    if path.is_file() and not again:
        refuse("baseline-exists", "a baseline is stored already; --again replaces it (nothing is recorded as made yet)")
    if t.names_changed():                                           # nothing stands (above): the states take the new names, with no step recorded
        for state in (t.state, t.other_state()):
            if state is t.top_state or state.path.is_file():
                state.data["names"] = t.fingerprints()
                state.data["steps"] = {}
                state.save()
    listings = {}
    for key, (call, names) in sorted(listings_of(t).items()):
        got = t.aws.read(call, "baseline")
        listings[key] = sorted(names(got or {}))
        if key == "buckets" and isinstance((got or {}).get("Owner", {}).get("ID"), str):
            t.top_state.learn(canonical_user_id=got["Owner"]["ID"])
    endpoint = t.aws.read(c_endpoint(), "baseline") or {}
    host = str(endpoint.get("endpointAddress", ""))
    if host:
        label = host.split(".")[0]
        t.top_state.learn(endpoint=host, endpoint_prefix=label[:-4] if label.endswith("-ats") else label)
    t.refresh_literals()
    write_atomic(path, dump({"v": 1, "at": now(), "listings": listings}).encode("ascii"), durable=True)
    say("baseline: %d listing(s) stored (%s names in all); the endpoint and the account's canonical id are in the state, and are "
        "literals now." % (len(listings), sum(len(v) for v in listings.values())))
    return EXIT_OK


def plan_calls(rd: Rendered) -> List[Tuple[str, Call]]:
    out = [("create", c) for c in rd.built.creates] + [("read", c) for _k, c in rd.built.reads] + [("delete", c) for c in rd.built.deletes]
    if rd.step.listing:
        out.append(("listing", listing_of(rd.step.listing)[0]))
    return out


def cmd_plan(t: Twin, no_cli: bool) -> int:
    """Render everything, check every document, validate every call offline. Executes nothing: no call of this
    command reaches the account, and the CLI is only asked to read arguments."""
    env = None
    if not no_cli:
        env = t.aws.offline_env(t.render_dir)
        if not t.aws.offline_control(env):
            refuse("offline-control", "a real call under the offline settings did not fail: the settings are not offline, so no call is "
                   "given to the CLI at all")
    record: List[Dict[str, Any]] = []
    bad, pending = 0, 0
    seen: Dict[Tuple[str, ...], Tuple[str, str]] = {}
    listed: List[Call] = []                                         # every call this plan lists: what the operator role's policy is held to
    operator: Any = None
    managed: List[Any] = []                                         # the operator role's managed policies, each with its key alone
    # the code update's calls while the operator policy holds its action (update_grant()), and the configuration update's while it holds
    # its own (config_grant()): as a step's, before OTHER, which is last
    update = ([FUNCTION_CODE] if t.n.update_code and "function" in t.by_id else []) + (
        [FUNCTION_CONFIG] if t.n.update_config and "function" in t.by_id else [])
    for step in t.steps + update + [OTHER]:                         # the table, then the calls a command sends outside it
        try:
            rd = t.render(step)
            rd.render.write()
            if rd.render.unfit is not None:                         # what `apply` would print and refuse: refused here by the same name
                refuse(*rd.render.unfit)
        except TwinError as e:
            pending += 1
            say("  %-22s row %-5s REFUSED %s: %s" % (step.id, step.row, e.name, e.detail))
            record.append({"id": step.id, "row": step.row, "kind": step.kind, "refused": e.name})
            continue
        calls = plan_calls(rd)
        listed += [call for _mode, call in calls]
        if step.id == "operator-role":
            operator = rd.render.obj("operator-role-policy")
            managed += [rd.render.obj("operator-erase-policy")] if t.n.erase else []
        if step.id == "operator-budget-policy":
            managed += [rd.render.obj("operator-budget-policy")]
        # the budget's line by hand is given to the CLI too, and held to neither policy: it is the owner's, under the owner's identity
        by_hand = [c_create_budget(t, rd.render)] if step.id == "budget" else []
        failed = 0
        for _mode, call in calls + [("by hand", c) for c in by_hand]:
            if env is None:
                continue
            key = tuple(call.argv())
            if key not in seen:
                seen[key] = t.aws.validate(call, env)
            if seen[key][0] == "refused":
                failed += 1
                say("  %s %s: the CLI refuses its arguments: %s" % (call.service, call.op, seen[key][1][-600:]), err=True)
        bad += 1 if failed else 0
        note = " provisional (%s)" % ", ".join(sorted(rd.render.provisional)) if rd.render.provisional else ""
        say("  %-22s row %-5s %-8s %2d call(s) %2d document(s) %s%s"
            % (step.id, step.row, step.kind, len(calls), len(rd.render.texts), "REFUSED BY THE CLI" if failed else "ok", note))
        entry = {"id": step.id, "row": step.row, "kind": step.kind, "provisional": sorted(rd.render.provisional),
                 "documents": sorted(rd.render.texts), "inputs": dict(rd.render.inputs),
                 "creates": [c.argv() for c in rd.built.creates], "reads": [c.argv() for _k, c in rd.built.reads],
                 "deletes": [c.argv() for c in rd.built.deletes]}
        if by_hand:
            entry["by_hand"] = [c.argv() for c in by_hand]
        record.append(entry)
    other = record.pop()                                            # OTHER's entry: no step of the table
    if operator is None and t.n.rehearsal:
        # THE REHEARSAL'S CALLS ARE SENT UNDER THE OPERATOR ROLE TOO, and its table holds no role: one call stands in its
        # plan alone (the shadow's update) and was held to the policy by nothing. The twin's policy is rendered here from
        # the same names, written nowhere, and held to every call this plan lists. A policy that cannot be rendered holds
        # nothing: that is said and fails the plan.
        try:
            twin = Twin(t.top, t.render_dir, False)
            operator = twin.render(twin.step("operator-role")).render.obj("operator-role-policy")
        except TwinError as e:
            pending += 1
            say("  the operator role's policy could not be rendered for the rehearsal's calls (%s): they are held to nothing" % e.name,
                err=True)
    # the operator role's policy, held to every call listed above: the owner makes the role from this render by hand. With the budget's switch
    # or erase-car's its inline policy and the managed ones together, as one set of statements: what IAM evaluates is the union of the two
    if operator is not None:
        operator = {"Version": operator.get("Version"),
                    "Statement": [st for doc in [operator] + managed for st in _listed(doc.get("Statement", []))]}
    gaps = operator_gaps(operator, listed) if operator is not None else []
    for gap in gaps:
        say("  the operator role's policy: %s" % gap, err=True)
    if FUNCTION_CODE in update:
        # THE LIVE GAP, which no read of plan's sees: the role in the account was made from a render without the action
        say("  the operator role's policy holds %s for `update-code function` while a code update is due or on record: a role made "
            "from an earlier render lacks it, which `twinctl status` reads (operator-role: its policy is not the render); the role is "
            "changed by the owner, by hand (IAM)" % UPDATE_ACTION)
    if FUNCTION_CONFIG in update:
        say("  the operator role's policy holds %s for `update-config function` while a fleet car's steps, the pull steps or the "
            "orders' shadow's are in the table or a configuration update is on record: a role made from an earlier render lacks it, "
            "which `twinctl status` reads; the role is changed by the owner, by hand (IAM)" % CONFIG_ACTION)
    # THE CALLS WHOSE SAMPLE REPLY FAILED ITS OWN VALIDATION: the CLI read their options' names, the required options and each
    # value's form, and never ran the service model's validation of the call's own arguments. Named by service and operation.
    names_only = sorted({"%s %s" % (key[0], key[1]) for key, (verdict, _said) in seen.items() if verdict == "read, sample fails"})
    write_atomic(t.render_dir / ("rehearsal-plan.json" if t.n.rehearsal else "plan.json"),
                 dump({"v": 1, "validated_by_the_cli": env is not None, "steps": record, "other": other,
                       "listings": [call.argv() for _key, (call, _names) in sorted(listings_of(t).items())],
                       "read_names_and_forms_only": names_only,
                       "operator_policy_gaps": gaps}).encode("ascii"))
    verdicts = [v for v, _said in seen.values()]
    read = ("Of %d distinct call(s) the CLI read %d offline; for %d of them its own sample reply then failed its own validation, so "
            "only the options' names, the required options and each value's form were read and the model's validation of the call's "
            "own arguments never ran; %d take an output file and know no skeleton, so their arguments were read by nothing"
            % (len(seen), verdicts.count("read") + verdicts.count("read, sample fails"), verdicts.count("read, sample fails"),
               verdicts.count("no skeleton")))
    if names_only:
        say("  read by option names and value forms only (service and operation, no value): %s" % ", ".join(names_only))
    say("plan: %d step(s); %d refused for an input that is not there or not fit; %d refused by the CLI; %d gap(s) in the operator role's policy%s. "
        "%s. Nothing was executed. The renders: %s"
        % (len(t.steps), pending, bad, len(gaps), "" if operator is not None else " (the role's policy is not rendered here: not held)",
           read if env is not None else "The calls were NOT given to the CLI (--no-cli): the documents only", t.render_dir))
    return EXIT_OK if not bad and not pending and not gaps else EXIT_REFUSED


def twin_certificates(t: Twin) -> List[str]:
    cert = t.state.fact("certificate_id")
    return [cert] if cert else []


def cmd_status(t: Twin, after_trip: bool = False) -> int:
    """The proving reads of every step, as states. Never a value. `after_trip`: this is a trip's proof (trip_status()), and a set
    car's certificate still ACTIVE in it is the cut that did not reach it."""
    failed = 0
    role_ok = False                                                 # whether the breaker role reads as rendered (a proof below)
    say("status (%s):" % ("the rehearsal's set" if t.n.rehearsal else "the twin"))
    for step in t.steps:
        recorded = t.state.status(step.id)
        if step.id == "function" and recorded == "updating":
            # AN UPDATE THAT IS NOT SETTLED (a call that failed, a reply that was lost): the function is read and the record settled by
            # its kind (the code to the zip it is; a configuration by its recorded hashes); when it is neither, that is said, and the
            # record stays as it is
            update = t.state.data["steps"]["function"].get("update")
            command = "update-config" if isinstance(update, dict) and update.get("kind") == "config" else "update-code"
            try:
                settle_function(t)
            except TwinError as e:
                say("%s function: not settled (%s): %s" % (command, e.name, e.detail))
            recorded = t.state.status(step.id)
        if step.kind in ("action", "empty"):
            if step.kind == "action":
                say("  %-22s row %-5s %-10s (an action: nothing to read%s)" % (step.id, step.row, recorded, run_again_note(t, step.id)))
            continue
        try:
            rd = t.render(step, strict=False)
            if step.id in E3_STEPS:
                # state words only (read, as rendered; differs, by field; not found; not read (denied)), never an amount. In a trip's
                # proof nothing of the budget is read: the stop sends the same calls with and without the switch
                say("  %-22s row %-5s %-10s %s" % (step.id, step.row, recorded, E3_NOT_IN_A_STOP if after_trip else e3_words(t, rd)))
                continue
            if not rd.built.reads:
                # the certificate without its id, and the steps whose render stands on it: "not found" would be the word of no
                # read at all
                say("  %-22s row %-5s %-10s no read: the state holds no id to read it by%s"
                    % (step.id, step.row, recorded, " (`twinctl recover certificate` puts it back from a reply)" if recorded in OURS else ""))
                continue
            present, diffs = observe(t, rd)
        except TwinError as e:
            say("  %-22s row %-5s %-10s not read (%s)" % (step.id, step.row, recorded, e.name))
            continue
        found = "not found" if not present else ("as rendered" if not diffs else "DIFFERS: " + "; ".join(diffs))
        if present and POLICY_DIFFERS in diffs and step.id in DEVICE_POLICY_STEPS and not t.n.rehearsal:
            failed += 1
            found += " (FAIL: what the render refuses a device is not refused: `twinctl update-policy %s`)" % step.id
        if version_unsettled(t, step.id):
            found += (" (an `update-policy` was sent and no new version of it was read: `twinctl update-policy %s` settles it; until then the step "
                      "takes no teardown)" % step.id)
        elif isinstance(t.state.data["steps"].get(step.id, {}).get("versions"), dict):
            found += " (the version before is kept: `twinctl update-policy %s --done` or `--back`)" % step.id
        if step.id == "rule" and present and any(d.startswith(RULE_DIFFERS) for d in diffs):
            found += " (its SQL: `twinctl update-rule`, inside a planned cut)"
        if step.id == "cost-alarms" and not present and any(t.state.status(s) in OURS for s in GO_LIVE):
            failed += 1
            found += " (FAIL: the twin was made live without them, and nothing counts what they count: `twinctl apply cost-alarms`)"
        if not present and step.id in GO_LIVE:
            found = NOT_LIVE                                        # the rule and the certificate are read, and are not live
        if rd.render.provisional and present:
            found += " (the render is provisional)"
        if step.id == "function" and present:
            found += zip_note(t) + source_note(t)
            if t.n.update_config and "its environment is not the render" in diffs:
                found += (" (the function's time-out and environment are not the breaker's set's: `twinctl update-config function` puts "
                          "them there)")
        if step.id == "breaker-role":
            role_ok = present and not diffs and not rd.render.provisional
        say("  %-22s row %-5s %-10s %s" % (step.id, step.row, recorded, found))
    # The image transport: every push the state records that is not `pushed` (cmd_push records one before it is sent): said, never a failure
    for key, push in sorted((t.state.data.get("pushes") or {}).items()):
        status = str(push.get("status", "pushed")) if isinstance(push, dict) else "?"
        if status != "pushed":
            say("push %s: %s" % (key, PUSH_SAID.get(status, "%s: a record twinctl does not write" % status)))
    if t.n.rehearsal:
        return EXIT_OK
    n = t.n
    certs = twin_certificates(t)

    def tried(what: str, read: Callable[..., Any], *args: Any) -> Any:
        """A read of status's own that neither assertion stands on: refused, it is said in its place, and nothing after it
        is kept from being read (the first render of the operator role's policy lacked one read, and the denial hid
        both assertions). The result is the reply, or the refusal itself."""
        try:
            return read(*args)
        except TwinError as e:
            say("%s: not read (%s)" % (what, e.name))
            return e

    def traffic(cert: str) -> Any:
        return _policy_of(t.aws.read(R("iot", "describe-certificate", "--certificate-id", cert)), "certificateDescription"), _attached(t)

    rule = tried("traffic: the rule", lambda: _policy_of(t.aws.read(R("iot", "get-topic-rule", "--rule-name", n.rule)), "rule"))
    if not isinstance(rule, TwinError):
        say("traffic: the rule is %s" % ("not there" if rule is None else ("DISABLED" if rule.get("ruleDisabled") else "enabled")))
    if _live(t, "link-lost-rule"):
        lost = tried("traffic: the link-lost rule",
                     lambda: _policy_of(t.aws.read(R("iot", "get-topic-rule", "--rule-name", n.link_lost_rule)), "rule"))
        if not isinstance(lost, TwinError):
            say("traffic: the link-lost rule is %s (a trip leaves it as it is)"
                % ("not there" if lost is None else ("DISABLED" if lost.get("ruleDisabled") else "enabled")))
    for cert in certs:
        got = tried("traffic: the certificate", traffic, cert)
        if isinstance(got, TwinError):
            continue
        d, (policy, thing, kind) = got
        say("traffic: the certificate is %s; the policy is %s; the thing is %s"
            % ("not there" if d is None else str(d.get("status")), "attached" if policy else "NOT attached",
               ("attached (%s)" % ("exclusive" if kind == "EXCLUSIVE_THING" else "not exclusive")) if thing else "NOT attached"))
    cars = fleet_set(t)
    for k in [j for j in FLEET_CARS if t.state.status("fleet-certificate-%d" % j) in OURS and _fleet_cert(t, j)[0]]:
        # each fleet certificate that is made, its state, its policy and its thing
        def car_traffic(k: int = k) -> Any:
            return (_policy_of(t.aws.read(R("iot", "describe-certificate", "--certificate-id", str(_fleet_cert(t, k)[0]))), "certificateDescription"),
                    _fleet_attached(t, k))
        got = tried("traffic: car %d's certificate" % k, car_traffic)
        if isinstance(got, TwinError):
            continue
        d, (policy, thing, kind) = got
        say("traffic: car %d's certificate is %s; its policy is %s; its thing is %s"
            % (k, "not there" if d is None else str(d.get("status")), "attached" if policy else "NOT attached",
               ("attached (%s)" % ("exclusive" if kind == "EXCLUSIVE_THING" else "not exclusive")) if thing else "NOT attached"))
    breaker_keys = breaker_alarm_keys(t)
    keys = breaker_keys + (list(PULL_ALARMS) if _live(t, "pull-alarm") else []) + (["errors"] if n.notice else [])
    keys += (list(LINK_LOST_ALARMS) if _live(t, "link-lost-alarms") else [])
    states = tried("the alarms", lambda: _alarm_states(t, keys))
    # whether every breaker alarm is armed, as fleet-active-k's pre read it (alarms_block()): a proof below
    let: Any = {}
    if not isinstance(states, TwinError):
        let = tried("the data since an alarm's change", lambda: passed_alarms(t, {k: states.get(k) for k in breaker_keys}))
    let = {} if isinstance(let, TwinError) else let
    armed = not isinstance(states, TwinError) and all(
        states.get(key) is not None and (states[key].get("StateValue") != "ALARM" or key in let) and states[key].get("ActionsEnabled") is True
        for key in breaker_keys)
    for key, a in sorted(({} if isinstance(states, TwinError) else states).items()):
        if a is None:
            say("alarm %-10s not there" % key)
            continue
        targets = []
        for action in a.get("AlarmActions", []) or []:
            targets.append("the function" if action == n.function_arn else ("the notice topic" if action == n.topic_arn else "SOMETHING ELSE"))
        say("alarm %-10s %s; actions %s; targets: %s" % (key, a.get("StateValue"), "enabled" if a.get("ActionsEnabled") is True
                                                         else "DISABLED", ", ".join(targets) or "nothing"))
    # The file the alarms' steps above are held to (`as rendered`, or how they differ), by its sha256: what the burst tool is
    # given, so that a burst is sized on the file the alarms stand on and on no other (sdv/cloud/burst). A hash
    # of the file's bytes, never a count of it.
    digest = tried("thresholds: the file the alarms are rendered from", n.thresholds_sha256)
    if not isinstance(digest, TwinError):
        say("thresholds: the file the alarms are rendered from has sha256 %s (the burst tool takes it as --thresholds-sha256)" % digest)
    # THE TWO ASSERTIONS. A read one of them stands on that is refused FAILS it: what cannot be read is no pass.
    try:
        fn = _policy_of(t.aws.read(R("lambda", "get-function", "--function-name", n.function)), "Configuration")
    except TwinError as e:
        fn = None
        failed += 1
        say("FAIL: the function could not be read (%s: %s): its certificates are not compared" % (e.name, e.detail), err=True)
    else:
        if fn is None:
            say("the function is not there: its certificates cannot be compared")
    lists_ok = False                                                # assertion 1 and the time-out assertion, both ok
    fleet_words = bool(t.fleet_cars or cars)                        # with no fleet key the new checks print only on a failure
    if fn is not None:
        conc = tried("the function's reserved concurrency",
                     lambda: t.aws.read(R("lambda", "get-function-concurrency", "--function-name", n.function)) or {})
        if not isinstance(conc, TwinError):
            say("the function's reserved concurrency: %s" % conc.get("ReservedConcurrentExecutions", "none"))
        variables = _policy_of(fn, "Environment", "Variables") or {}
        named = sorted(x for x in str(_policy_of(fn, "Environment", "Variables", "TWIN_CERTIFICATE_ARNS") or "").split(",") if x)
        want = sorted(n.arn("iot", "cert/" + c) for c in certs + [str(_fleet_cert(t, k)[0]) for k in cars])
        if variables.get(PULL_VARIABLE) != breaker_pull(t):
            failed += 1
            say("FAIL: the pull certificate in the function's environment is not the twin's: `twinctl update-config function`; until then the "
                "alarm pulls cuts nothing", err=True)
        if named != want:
            failed += 1
            say("FAIL: the certificates in the function's environment are not exactly the twin's (%d named, %d of the twin): a "
                "certificate outside the function is outside the breaker" % (len(named), len(want)), err=True)
        else:
            say("ok: the function's environment names exactly the twin's %d certificate(s)" % len(want))
        # ASSERTION 1, the cost cap's: the client ids and the policies too, the policies in the set's form and paired with
        # the certificates by position; and THE TIME-OUT ASSERTION: the function's time-out holds the count of its own lists
        try:
            rendered = set_environment(t, cars)
        except TwinError as e:
            # one failure, said once: nothing is compared with a render that could not be made
            rendered = {}
            failed += 1
            say("FAIL: the set's environment could not be rendered (%s): the function's client ids and policies are not compared with it"
                % e.name, err=True)
        clients_ok = bool(rendered) and (sorted(_listed_names(variables.get("TWIN_CLIENT_IDS")))
                                         == sorted(_listed_names(rendered.get("TWIN_CLIENT_IDS"))))
        pairs_ok = bool(rendered) and _pairs(variables) == _pairs(rendered)
        if rendered and not clients_ok:
            failed += 1
            say("FAIL: the client ids in the function's environment are not exactly the set's (%d named, %d of the set): a client outside "
                "the function is outside the breaker" % (len(_listed_names(variables.get("TWIN_CLIENT_IDS"))),
                                                         len(_listed_names(rendered.get("TWIN_CLIENT_IDS")))), err=True)
        if rendered and not pairs_ok:
            failed += 1
            say("FAIL: the policies in the function's environment are not the set's, paired by position with its certificates: each "
                "certificate's own policy is what the breaker detaches from it", err=True)
        if clients_ok and pairs_ok and fleet_words:
            say("ok: the function's client ids and policies are the set's, paired by position")
        timeout = fn.get("Timeout")
        counted = breaker_counted_s(variables)
        timeout_ok = isinstance(timeout, int) and not isinstance(timeout, bool) and timeout >= counted
        if not timeout_ok:
            failed += 1
            say("FAIL: the function's time-out is under the count of its own lists (breaker.py, THE TIME IT HAS): the runtime would end a "
                "trip before its last steps", err=True)
        elif fleet_words:
            say("ok: the function's time-out holds the count of its lists")
        lists_ok = named == want and clients_ok and pairs_ok and timeout_ok
    try:
        listed = (t.aws.read(LISTINGS["certificates"][0]) or {}).get("certificates", []) or []
    except TwinError as e:
        failed += 1
        say("FAIL: the account's certificates could not be listed (%s: %s): whether an ACTIVE one is outside the twin's set is not "
            "known" % (e.name, e.detail), err=True)
        return EXIT_REFUSED
    # TWO SETS: the twin's data certificate, which the function's environment names (above, unchanged),
    # and the pull certificate, which holds no IoT data permission and has a variable and a cut of its own. An ACTIVE certificate outside
    # the union fails; the pull certificate ACTIVE is said, and is no failure while its own cut stands (pull_block()), but after a trip.
    pull = pull_certificates(t)
    fleet = {k: str(_fleet_cert(t, k)[0]) for k in cars}           # the set's own certificates, a third set beside the two
    outside_set = [c for c in listed if c.get("status") == "ACTIVE" and c.get("certificateId") not in certs and c.get("certificateId") not in pull
                   and c.get("certificateId") not in fleet.values()]
    union = "the twin's set and the pull certificate" if pull else "the twin's set"
    if fleet:
        union = "the twin's set, the fleet's set" + (" and the pull certificate" if pull else "")
    if outside_set:
        failed += 1
        say("FAIL: %d ACTIVE certificate(s) of the account are outside %s: the breaker does not act on them"
            % (len(outside_set), union), err=True)
    else:
        say("ok: no ACTIVE certificate of the account is outside %s (%d listed)" % (union, len(listed)))
    for cert in pull:
        state = [str(c.get("status")) for c in listed if c.get("certificateId") == cert]
        block = tried("the pull certificate's cut", lambda: pull_block(t)) if state == ["ACTIVE"] and not after_trip else None
        if state == ["ACTIVE"] and (after_trip or block):
            failed += 1
            say("FAIL: the pull certificate is ACTIVE and %s. `twinctl apply pull-inactive`"
                % ("the trip's cut did not reach it" if after_trip else
                   "its cut could not be read" if isinstance(block, TwinError) else block), err=True)
            continue
        say("the pull certificate is ACTIVE: active: a board day (`twinctl apply pull-inactive` ends it)" if state == ["ACTIVE"] else
            "the pull certificate is INACTIVE" if state == ["INACTIVE"] else "the pull certificate is not listed in its one state")
    # A SET CAR'S CERTIFICATE ACTIVE IS NO FAILURE ONLY WHILE THE BREAKER'S PROOF FOR IT STANDS: its fleet-active-k
    # `done`; function-status, the dry trip, every alarm test and reattach-policy `done`, none stale; the breaker role read as rendered;
    # assertion 1 and the time-out assertion ok; and every breaker alarm armed, as fleet-active-k's pre read it. What twinctl
    # cannot refuse beforehand (an update-code, a role the owner remade, a trip that did not cut, an alarm's own run that did not) takes
    # one of them back, and the certificate then FAILs with the way out. In a TRIP'S OWN STATUS, its proof, a set car's certificate still
    # ACTIVE is the cut that did not reach it, whatever the records say: trip_failed() takes the dry trip back only after this
    tests = [s.id for s in t.steps if s.id.startswith("alarm-test-")]
    proof = armed and role_ok and lists_ok and all(t.state.status(s) == "done"
                                                   for s in ["function-status", "dry-trip"] + tests + ["reattach-policy"])
    for k, cert in sorted(fleet.items()):
        if [str(c.get("status")) for c in listed if c.get("certificateId") == cert] != ["ACTIVE"]:
            continue
        if after_trip:
            failed += 1
            say("FAIL: car %d's certificate is still ACTIVE after the trip: the cut did not reach it. Its three calls by hand (the trip's "
                "file), then `twinctl status`" % k, err=True)
        elif proof and t.state.status("fleet-active-%d" % k) == "done":
            say("car %d's certificate is ACTIVE: active: a fleet session (`twinctl apply fleet-inactive-%d` ends it)" % (k, k))
        else:
            failed += 1
            say("FAIL: a fleet certificate is ACTIVE and the breaker's proof is taken back: `twinctl apply fleet-inactive-%d`" % k, err=True)
    return EXIT_REFUSED if failed else EXIT_OK


# --- the stop's four calls by hand: written out FIRST, for this twin, as far as the names file and the state give them

# What stands in a call by hand for a value that is not there. A value's place is never left empty and never filled
# with a guess: the slot stays, the line it stands in is written as a comment (it runs nothing), and the key the value
# comes from is said.
SLOT_RULE, SLOT_THING, SLOT_POLICY, SLOT_CERT, SLOT_ARN = "<RULE>", "<THING>", "<POLICY>", "<CERT_ID>", "<the certificate's ARN>"
SLOT_REGION, SLOT_PROFILE = "<REGION>", "<PROFILE>"
# The manual stop's four calls with no name in them: all that is ever PRINTED of them. The values are
# in the file, never on the terminal.
STOP_BY_HAND = tuple("aws " + " ".join(c.argv()) for c in stop_calls(SLOT_RULE, SLOT_THING, SLOT_POLICY, SLOT_CERT, SLOT_ARN))
# What each slot is made of, by its KEY: printed when no file could be written, so that a stop is never left with
# placeholders that nothing explains. The two endings are stop_names()' own, with the key's name where the prefix goes.
HAND_KEYS = ("What each placeholder is made of, by its key: %s is `%s` and %s is `%s`, with the value of TWIN_PREFIX where the key's name "
             "stands; %s is the value of TWIN_THING; %s is the state's fact certificate_id (state.json), and the certificate's ARN is "
             "that id after `cert/`, in the IoT service of TWIN_REGION and TWIN_ACCOUNT; each call also takes --region with TWIN_REGION "
             "and --profile with TWIN_PROFILE."
             % ((SLOT_RULE, stop_names("TWIN_PREFIX", "", False)[0], SLOT_POLICY, stop_names("TWIN_PREFIX", "", False)[1], SLOT_THING,
                 SLOT_CERT)))
HAND_FILE = "trip-by-hand.txt"                  # in the state directory, UNREDACTED: the four calls with this twin's own values
HAND: Optional[Path] = None                     # this run's file of them, once it is written: main() resets it, hand_first() sets it
HAND_FOR = "this twin"                          # whose calls that file holds: the twin's, or the rehearsal's set's (hand_first() sets it)
# What a call by hand says of a profile the names file does not give in its form. The manual stop writes the four calls with no
# --profile (the operator profile is the shell's): a profile that is not there costs no call its other values.
PROFILE_LEFT_OFF = (": --profile is left off the calls, which then run under the shell's own profile; run them under the operator profile "
                    "(AWS_PROFILE, or --profile NAME on each line)")
# The read that finds the certificate's id where the state does not give it: a comment of the file, never a line of its own
# to run among the four (they stay the manual stop's and nothing else).
FIND_CERT = ("# TO FIND THE CERTIFICATE'S ID where the state does not give it, a read that changes nothing (each target it lists is a "
             "certificate's ARN, and the id is what follows `cert/`; with it the two calls above are whole):")
# the same read for a fleet car whose certificate's id is not put in, by its own policy
FIND_FLEET_CERT = "# TO FIND CAR %d'S CERTIFICATE'S ID the same way, by its own policy (with it its two calls above are whole):"
INVOKED = False                                 # whether this run's trip reached its invoke: main() sets it, cmd_trip raises it
THROTTLED = "TooManyRequestsException"          # what the service answers an invoke it has no concurrency for (from memory)


def stop_certificate(state_dir: Path, rehearsal: bool, given: Dict[str, str]) -> Tuple[Optional[str], str]:
    """THE CERTIFICATE'S ID FOR THE CALLS BY HAND: (the id the state records, "") when the state is THIS twin's, else
    (None, why it is not put in: a sentence with no value in it). The id is a fact of the state, and the names beside it
    in the file are the names file's. A state that was made under another account, region, prefix or thing recorded
    ANOTHER TWIN'S certificate: that id beside this twin's names would send the owner's own deactivation and detach to
    it. So the id is taken only from a state whose recorded names (STOP_NAMES, as salted fingerprints) are the names
    file's now. A state that records no names yet (one made before its first write, or one whose entry `names` was
    taken out on the salt-missing advice) gives its certificate with no comparison: it is taken as the driver takes
    it everywhere, bound with its next write. Reads only: no salt is made here, and nothing is written."""
    try:
        state = State(state_dir / "rehearsal" if rehearsal else state_dir)
    except TwinError as e:
        return None, "the state cannot be read (%s)" % e.name
    cert = state.fact("certificate_id")
    if not cert:
        return None, "the state records no certificate: none was made from this state directory, or the state lost its id"
    if not re.fullmatch(r"[0-9a-f]{64}", cert):                     # the form the driver itself records one in (_after_certificate())
        return None, "what the state records as its certificate has not the form of a certificate's id: it is not put into a call"
    had = state.data.get("names")
    if isinstance(had, dict):
        try:
            s = (state_dir / "salt").read_bytes()
        except OSError:
            return None, ("the state directory's file `salt` is gone, so the names the state was made under cannot be compared with the "
                          "names file's: its certificate is not put beside them")
        other = [k for k in STOP_NAMES if k not in given or had.get(k) != fingerprint(s, k, given[k])]
        if other:
            return None, ("the state's records were made under names the names file does not give now (%s): its certificate may be "
                          "another twin's, and is not put beside these names" % ", ".join(other))
    return cert, ""


# the head line the file of the calls by hand gains when a fleet car's certificate is on record, and the line said
FLEET_HEAD = "# and three calls for each fleet car whose certificate the state records, after the four: its INACTIVE, its connection, its policy."
HAND_FLEET = False                              # whether this run's file holds a fleet car's calls: hand_first() sets it


def stop_fleet(state_dir: Path, given: Dict[str, str]) -> List[Tuple[int, Optional[str], Optional[str], str, str]]:
    """THE FLEET'S CALLS BY HAND: for each car whose certificate id the state records, (k, the id or None, its thing or
    None, why the thing is not put in, why the id is not). The id is put in by stop_certificate()'s rule: only when the state is
    this twin's (the four names the state was made under are the names file's now). WHERE THE TWO CANNOT BE COMPARED (another value
    of one of the four, the salt gone) the car is kept, with its id withheld and the twin's own reason, and a state that
    cannot be read keeps each car the names file gives a thing for, its id withheld: today's rule, by which the twin's own id stays a
    slot. The thing is the names file's, read leniently, and where the state can be compared, only when it is the name the state's
    records were bound to (FLEET_BOUND): another one stays a commented slot, named by its key. Reads only; nothing is written."""
    try:
        state = State(state_dir)
    except TwinError as e:
        return [(k, None, given["TWIN_FLEET_THING_%d" % k], "", "the state cannot be read (%s): whether it records car %d's certificate is "
                 "not known, and its calls are written because the names file gives its thing" % (e.name, k))
                for k in FLEET_CARS if given.get("TWIN_FLEET_THING_%d" % k)]
    had = state.data.get("names")
    s: Optional[bytes] = None
    no_cert = ""
    if isinstance(had, dict):
        try:
            s = (state_dir / "salt").read_bytes()
        except OSError:
            no_cert = ("the state directory's file `salt` is gone, so the names the state was made under cannot be compared with the names "
                       "file's: its fleet certificates are not put beside them")
        else:
            other = [k for k in STOP_NAMES if k not in given or had.get(k) != fingerprint(s, k, given[k])]
            if other:
                no_cert = ("the state's records were made under names the names file does not give now (%s): its fleet certificates may be "
                           "another twin's, and are not put beside these names" % ", ".join(other))
    out: List[Tuple[int, Optional[str], Optional[str], str, str]] = []
    for k in FLEET_CARS:
        cert = state.fact("fleet_certificate_id_%d" % k)
        if not cert or not re.fullmatch(r"[0-9a-f]{64}", cert):
            continue
        key = "TWIN_FLEET_THING_%d" % k
        thing, why = given.get(key), ""
        if thing is None:
            why = "%s is not given" % key
        elif not no_cert and isinstance(had, dict) and s is not None and key in had and had[key] != fingerprint(s, key, thing):
            thing, why = None, "%s gives another name than the one the state's records were bound to" % key
        out.append((k, None if no_cert else cert, thing, why, no_cert))
    return out


def hand_text(state_dir: Path, rehearsal: bool) -> Tuple[str, List[str]]:
    """THE FILE OF THE MANUAL STOP'S FOUR CALLS BY HAND: (its text; what is not filled in, each by the key its value comes from
    and with no value in it). Made from the names file as the stop reads it (names_given(), lenient: one fault in it
    does not cost the values that are in order) and from the state's one fact, the certificate's id, when the state
    is this twin's (stop_certificate()). FOR THIS TWIN AND NO OTHER, AS FAR AS THE TWO GIVE IT: a call whose every value
    is there is a line to run; a call that lacks one is a comment with the slot left in it, so nothing half filled can
    be run, and under the calls each open slot is said by its key. Nothing is guessed: a thing that does not begin with
    the prefix leaves both out, as Names refuses the pair."""
    given, unfit = names_given(state_dir, lenient=True)
    if "TWIN_REGION" not in given and "TWIN_REGION" not in unfit:
        given["TWIN_REGION"] = REGION_DEFAULT                       # as Names takes it when the key is not set, from names read whole
    absent = {k: "%s %s" % (k, unfit.get(k, "is not given")) for k in STOP_NAMES + ("TWIN_PROFILE",) if k not in given}
    prefix, thing = given.get("TWIN_PREFIX"), given.get("TWIN_THING")
    if prefix is not None and thing is not None and not thing.startswith(prefix):
        absent["TWIN_PREFIX"] = absent["TWIN_THING"] = ("TWIN_THING does not begin with TWIN_PREFIX: one of the two is not this twin's, "
                                                        "and neither is put in")
        prefix = thing = None
    rule = policy = client = None
    if prefix is not None:
        rule, policy, named = stop_names(prefix, thing or "", rehearsal)
        client = named or None
    elif not rehearsal:
        client = thing
    region, account, profile = given.get("TWIN_REGION"), given.get("TWIN_ACCOUNT"), given.get("TWIN_PROFILE")
    cert, no_cert = stop_certificate(state_dir, rehearsal, given)
    arn = arn_of("iot", region, account, "cert/" + cert) if cert and region and account else None
    filled: Dict[str, Optional[str]] = {SLOT_RULE: rule, SLOT_THING: client, SLOT_POLICY: policy, SLOT_CERT: cert, SLOT_ARN: arn,
                                        SLOT_REGION: region, SLOT_PROFILE: profile}
    reason: Dict[str, str] = {}
    for slot, key in ((SLOT_RULE, "TWIN_PREFIX"), (SLOT_THING, "TWIN_PREFIX" if rehearsal else "TWIN_THING"), (SLOT_POLICY, "TWIN_PREFIX"),
                      (SLOT_REGION, "TWIN_REGION"), (SLOT_PROFILE, "TWIN_PROFILE")):
        if filled[slot] is None:
            reason[slot] = absent[key] + (PROFILE_LEFT_OFF if slot == SLOT_PROFILE else "")
    if cert is None:
        reason[SLOT_CERT] = "certificate_id, a fact of the state: " + no_cert
    if arn is None:
        reason[SLOT_ARN] = "it is made of certificate_id, TWIN_REGION and TWIN_ACCOUNT: " + "; ".join(
            x for x in (no_cert, absent.get("TWIN_REGION"), absent.get("TWIN_ACCOUNT")) if x)
    lines = []
    for call in stop_calls(rule or SLOT_RULE, client or SLOT_THING, policy or SLOT_POLICY, cert or SLOT_CERT, arn or SLOT_ARN):
        # the profile is the shell's for the manual stop: where the names file gives none in its form, the call keeps every other value
        # and is written WITHOUT --profile, never as a comment for that slot alone (the tail says so)
        argv = call.argv() + ["--region", region or SLOT_REGION] + (["--profile", profile] if profile else [])
        left = [a for a in argv if a in reason]
        lines.append(("# NOT FILLED IN (%s): aws %s" % (", ".join(left), " ".join(argv))) if left else "aws " + shlex.join(argv))
    # then, for each fleet car whose certificate id the state records, its three calls, by today's rule
    fleet = [] if rehearsal else stop_fleet(state_dir, given)
    finds: List[str] = []                                           # the read that finds a withheld fleet id
    for k, cert_k, thing_k, why_k, no_cert_k in fleet:
        policy_k = (prefix + "-device-%d" % k) if prefix is not None else None
        slots = {"<FLEET_THING_%d>" % k: thing_k, "<FLEET_POLICY_%d>" % k: policy_k, "<FLEET_CERT_ID_%d>" % k: cert_k,
                 "<car %d's certificate's ARN>" % k: arn_of("iot", region, account, "cert/" + cert_k) if cert_k and region and account else None}
        thing_slot, policy_slot, cert_slot, arn_slot = list(slots)
        if thing_k is not None and prefix is not None and not thing_k.startswith(prefix):
            slots[thing_slot], why_k = None, "TWIN_FLEET_THING_%d does not begin with TWIN_PREFIX" % k
        for slot, value in slots.items():
            filled[slot] = value
            if value is None:
                reason[slot] = (why_k if slot == thing_slot else
                                absent.get("TWIN_PREFIX", "TWIN_PREFIX is not given") if slot == policy_slot else
                                "fleet_certificate_id_%d, a fact of the state: %s" % (k, no_cert_k) if slot == cert_slot else
                                "it is made of the state's fleet_certificate_id_%d, TWIN_REGION and TWIN_ACCOUNT: " % k + "; ".join(
                                    x for x in (no_cert_k, absent.get("TWIN_REGION"), absent.get("TWIN_ACCOUNT")) if x))
        for call in fleet_stop_calls(slots[thing_slot] or thing_slot, slots[policy_slot] or policy_slot, slots[cert_slot] or cert_slot,
                                     slots[arn_slot] or arn_slot):
            argv = call.argv() + ["--region", region or SLOT_REGION] + (["--profile", profile] if profile else [])
            left = [a for a in argv if a in reason]
            lines.append(("# NOT FILLED IN (%s): aws %s" % (", ".join(left), " ".join(argv))) if left else "aws " + shlex.join(argv))
        if cert_k is None and region and policy_k:
            find_k = R("iot", "list-targets-for-policy", "--policy-name", policy_k).argv() + ["--region", region]
            finds += [FIND_FLEET_CERT % k, "#   aws " + shlex.join(find_k + (["--profile", profile] if profile else []))]
    lacks: List[str] = []
    for why in dict.fromkeys(reason.values()):                      # each reason once, in the slots' order
        lacks.append("%s: %s" % (", ".join(slot for slot in filled if reason.get(slot) == why), why))
    whose = "THE REHEARSAL'S SET (--rehearsal) and NOT the twin" if rehearsal else "this twin"
    head = ["# twinctl trip: the manual stop's four calls by hand, written at %s as this trip's first act, before any of its "
            "checks." % now(),
            "# For %s, as far as the names file and the state give them. They are for when the function did not make the cut:" % whose,
            "# under the operator profile, in this order; `twinctl status` afterwards is the proof."] + ([FLEET_HEAD] if fleet else [])
    tail = []
    if lacks:
        tail = ["# NOT FILLED IN, each by the key its value comes from. A call that lacks a value is a comment above: it runs nothing."]
        tail += ["#   " + lack for lack in lacks]
    if cert is None and region and (policy or client):
        # the two calls that keep the device out wait for the id alone: the account itself gives it, by the policy's name (or
        # the thing's) that the names file gives. Both reads are in the operator role's policy.
        find = (R("iot", "list-targets-for-policy", "--policy-name", policy) if policy else
                R("iot", "list-thing-principals-v2", "--thing-name", str(client)))
        tail += [FIND_CERT, "#   aws " + shlex.join(find.argv() + ["--region", region] + (["--profile", profile] if profile else []))]
    tail += finds
    return "\n".join(head + lines + tail) + "\n", lacks


def hand_first(state_value: str, rehearsal: bool) -> None:
    """THE STOP'S FIRST ACT, BEFORE ANYTHING OF IT CAN BE REFUSED: the file of the four
    calls by hand is written into the state directory and its place is said. Whatever ends the trip afterwards (a key
    nobody knows, a names file with a fault, other names than the state's, the salt gone, a caller of another account,
    a render that cannot be made, a reply that cannot be written), the owner already holds the calls, and the refusal
    comes after them. Stopping is the safe direction: no ending of a trip leaves only a refusal.

    IT NEVER RAISES AND NEVER REFUSES: a stop is not ended by its own second net. Where no file can be written (no state
    directory is named, it would lie in a work tree, the write fails), the four calls are printed with their slots and
    the key each slot is made of. NOTHING OF THE FILE IS PRINTED: it holds the twin's own names, unredacted, and lies
    in the state directory; the terminal gets its place, the slots that stayed open and the keys' names."""
    global HAND, HAND_FOR, HAND_FLEET
    HAND = None
    HAND_FLEET = False
    HAND_FOR = "the rehearsal's set" if rehearsal else "this twin"
    why = ""
    lacks: List[str] = []
    text = ""
    tmp: Optional[Path] = None
    try:
        if not state_value:
            why = "no state directory is named"
        else:
            state_dir = Path(os.path.abspath(os.path.expanduser(state_value)))
            if REDACT.in_a_work_tree(state_dir / "x"):
                why = "the state directory would lie inside a work tree, where nothing of a twin is written"
            else:
                OUT.name(state_dir, "<state>")
                text, lacks = hand_text(state_dir, rehearsal)
                tmp = state_dir / (HAND_FILE + ".tmp")              # where write_atomic() writes before it takes the file's place
                write_atomic(state_dir / HAND_FILE, text.encode("utf-8"))
                HAND = state_dir / HAND_FILE
    except Exception as e:                                           # noqa: BLE001 - the stop goes on whatever its own file could not do
        why = "an error no check names (%s)" % type(e).__name__
    if HAND is None:
        say("trip: the file of the four calls by hand could NOT be written (%s); a file of that name from an earlier trip is not "
            "this run's. The four calls (sdv/cloud/README.md), under the operator profile:" % why, err=True)
        for line in STOP_BY_HAND:
            say("  " + line, err=True)
        say(HAND_KEYS, err=True)
        # The write may have got as far as its own first file and failed to put it in the file's place (the place is taken,
        # or an earlier trip's file cannot be replaced). That first file then holds THIS run's calls, whole: it is named, and
        # is the run's file from here on. One that does not hold them whole is nobody's, and is taken away.
        try:
            if tmp is not None and text and tmp.is_file():
                if tmp.read_bytes() == text.encode("utf-8"):
                    HAND = tmp
                else:
                    tmp.unlink()
        except Exception:                                            # noqa: BLE001 - as above: the stop goes on
            HAND = None
        if HAND is None:
            return
        say("trip: THIS RUN'S four calls, for %s, are whole in %s all the same: the write got as far as that file and could not put "
            "it in the file's place." % (HAND_FOR, HAND), err=True)
    else:
        say("trip: the four calls by hand (sdv/cloud/README.md), for when the function does not make the cut, are written out for %s "
            "before anything else: %s" % (HAND_FOR, HAND))
    HAND_FLEET = FLEET_HEAD in text
    if HAND_FLEET:                                                  # the second line, only with a fleet certificate on record
        say("trip: and three calls for each fleet car whose certificate the state records, in the same file")
    for lack in lacks:
        say("trip: by hand, NOT FILLED IN there: %s" % lack, err=True)
    if FIND_CERT in text or any(FIND_FLEET_CERT % k in text for k in FLEET_CARS):
        say("trip: by hand: where the certificate's id is not filled in, the file gives the read that finds it in the account.", err=True)


def write_calls(t: Twin, name: str, calls: Sequence[Call]) -> Path:
    """The calls as lines the owner can run, unredacted, in the render directory."""
    common = ["--region", t.n.region, "--profile", t.n.profile]
    path = t.render_dir / name
    write_atomic(path, ("\n".join("aws " + shlex.join(c.argv() + common) for c in calls) + "\n").encode("utf-8"))
    return path


WITHHELD_MESSAGE = ("(withheld from the capture: not the function's own failure message in its own sentence forms; it is read by hand, in "
                    "the state directory's replies)")
NO_KIND = "(not in the form an error's kind has)"


def captured_payload(obj: Any, data: bytes) -> bytes:
    """WHAT OF A FUNCTION'S PAYLOAD GOES INTO A CAPTURE: the rule of the terminal (error_said()), held for the copy too. A
    record of a run (no errorType) goes as it is, and so does a function error whose type is the breaker's own and whose
    message is, whole, in the function's own sentence forms (own_message()). Of ANY OTHER function error only the KIND
    goes, in the form a kind has: its message is not the function's contract (the runtime's, or an error from before the
    handler's first line, whose text may quote the environment), the redactor knows shapes and the literals it is given
    and nothing else, and a capture is what leaves the state directory. The whole payload stays in the state directory."""
    if not isinstance(obj, dict) or "errorType" not in obj:
        return data
    kind = obj.get("errorType")
    if kind == OWN_ERROR and own_message(obj.get("errorMessage")) is not None:
        return data
    return dump({"errorType": kind if isinstance(kind, str) and ERROR_KIND.fullmatch(kind) else NO_KIND,
                 "errorMessage": WITHHELD_MESSAGE}).encode("ascii")


def capture_replies(t: Twin, replies: Sequence[Tuple[str, str, Path, str]], capture: Path) -> None:
    """Replies into a capture directory, redacted: (service, operation, the reply's file, its name in the capture). Only
    replies of COPIED_REPLIES, and none that holds a field of ENCODED_REPLY_FIELDS: that is refused before anything is
    copied. All of them or none: they are staged in the state directory and copied as one."""
    staging = t.state_dir / "capture-staging"
    if staging.exists():
        for old in staging.iterdir():
            old.unlink()
    for service, op, src, name in replies:
        if (service, op) not in COPIED_REPLIES:
            refuse("reply-not-copied", "the replies of %s %s are not among those twinctl ever copies into a capture" % (service, op))
        try:
            data = src.read_bytes()
            obj = json.loads(data.decode("utf-8"))
        except (OSError, ValueError):
            refuse("reply-unreadable", "a reply that is to be copied is not JSON; it stays in the state directory")
        field = find_encoded(obj)
        if field:
            refuse("reply-holds-encoded-text", "a reply holds the field %s, which carries encoded text: nothing was copied. It stays in "
                   "the state directory, to be looked at; the field is left out, never decoded in place or masked" % field)
        write_atomic(staging / name, captured_payload(obj, data) if (service, op) == ("lambda", "invoke-payload") else data)
    try:
        REDACT.copy_tree(staging, capture, OUT.literals)
    except REDACT.RedactError as e:
        refuse("capture-refused", "the redactor refuses the copy (%s): a stop, not a retry; nothing was written" % e)


ACCOUNT_ID = re.compile(r"[0-9]{12}")
# The refusals of the runner that certainly sent nothing: no CLI to run, an argv it refuses, a write before it was armed, a
# call before the caller was read. Every other error of the invoke's own call leaves its outcome unknown (cmd_trip()).
INVOKE_NOT_SENT = ("cli-missing", "forbidden-option", "not-armed", "caller-not-read")
# With no CLI that runs, the manual stop's four calls cannot be run either: its fourth way is what is left, and is named.
NO_CLI = ("cli-missing", "cli-failed")
CONSOLE_WAY = ("With no AWS CLI that runs, the four calls cannot be run from here either: the manual stop's fourth way is the console "
               "(IoT Core: the certificate deactivated, the rule disabled; its labels from memory of the console).")


def console_way(refusal: str) -> str:
    """What is said after the four calls by hand when the refusal says that no CLI runs: the one way that needs none."""
    return CONSOLE_WAY if refusal in NO_CLI else ""


def trip_status(t: Twin) -> int:
    """`status` AS A TRIP'S PROOF, HELD TO THE ACCOUNT ONCE MORE. The caller is read again right before it. A profile
    repointed between two calls of one command (the CLI's own configuration, edited meanwhile; twinctl cannot cause it)
    would make the status ANOTHER account's: `not found` for every step and `ok: no ACTIVE certificate ...`, a wrong
    all-clear where the manual stop reads its proof. When the profile now answers
    for another account, no status is printed, that is said, and the trip ends as a refusal. An identity that cannot
    be read now keeps no status back, as it stops no trip: its lines then say what could not be read."""
    try:
        got = t.aws.read(c_identity(), "trip")
    except TwinError:
        got = None
    account = str(got.get("Account", "")) if isinstance(got, dict) else ""
    if ACCOUNT_ID.fullmatch(account) and account != t.n.account:
        say("trip: THE PROFILE NOW ANSWERS FOR ANOTHER ACCOUNT than the names file's: `status` is NOT read here, because it would be "
            "that account's and no proof for this twin (this trip's invoke went under the identity that was read first). Look at "
            "the CLI's configuration, then run `twinctl status`; if the cut is not there, RUN THE FOUR CALLS BY HAND.", err=True)
        return EXIT_REFUSED
    return cmd_status(t, after_trip=True)


def cmd_trip(t: Twin, capture: Optional[Path]) -> int:
    """The one-command stop. No approval: stopping is the safe direction, and the script cannot tell who asks anyway.
    For the same reason it goes on with what it has: `t.lacks` says what it could not load. The file of the four calls
    by hand is written already, before this was reached and before anything could refuse (hand_first())."""
    global INVOKED
    for lack in t.lacks:
        say("trip: " + lack, err=True)
    rd = t.render(Step("trip", "8", "the manual trip", lambda t, r: Built([_invoke(t, r, "invoke-trip", "trip")])))
    rd.render.write()
    # The caller. The stop is held to the ACCOUNT alone, not to the role (whoever may invoke the function may stop the
    # twin), and an identity that cannot be read does not stop it. An identity of ANOTHER account does: its function of the
    # same name is not this twin's breaker, and the `status` that follows would be that account's.
    # main() then names the four calls by hand once more, after the refusal.
    try:
        got = t.aws.read(c_identity(), "trip")
        if not isinstance(got, dict) or not ACCOUNT_ID.fullmatch(str(got.get("Account", ""))):
            # A reply that names no account (an empty one, one in another shape) is an identity that COULD NOT BE READ, like a
            # read that was denied or cut off: the stop goes on. It is not "another account": only a reply that names one is.
            refuse("identity-unreadable", "the reply to the read of the caller names no account")
    except TwinError as e:
        say("trip: the caller's identity could not be read (%s): the stop goes on, under whatever account the profile answers "
            "for" % e.name, err=True)
    else:
        if str((got or {}).get("Account", "")) != t.n.account:
            refuse("identity-other-account", "the caller's account is not the account of the names file: another account's function "
                   "is not invoked, and nothing was sent")
    t.aws.arm()
    call = rd.built.creates[0]
    sent = t.aws.count
    try:
        reply = t.aws.run(call, "trip")
    except Exception as e:                                           # noqa: BLE001 - told apart below; what was not sent is raised again
        # AN INVOKE THAT WAS SENT AND WHOSE ANSWER IS NOT KNOWN is no trip "refused before the function was invoked": the CLI
        # printed what is no JSON after the function did its work, was cut off, or its reply could not be written. The
        # function MAY HAVE RUN. Said so, and `status` follows as it follows a failed invoke: it is the proof. Only what
        # certainly sent nothing (INVOKE_NOT_SENT, or an error from before the CLI was run) stays a refusal before the invoke.
        if (e.name in INVOKE_NOT_SENT) if isinstance(e, TwinError) else (t.aws.count == sent):
            raise
        INVOKED = True
        name = e.name if isinstance(e, TwinError) else type(e).__name__
        say("trip: THE INVOKE WAS SENT AND ITS ANSWER IS NOT KNOWN (%s): THE FUNCTION MAY HAVE RUN. Read `status` below first; if the "
            "cut is not there, RUN THE FOUR CALLS BY HAND." % name, err=True)
        trip_status(t)
        if HAND is not None:
            say("trip: the four calls by hand, with %s's own values, are in %s" % (HAND_FOR, HAND), err=True)
        no_cli = console_way(name)
        if no_cli:
            say(no_cli, err=True)
        return EXIT_REFUSED
    INVOKED = True
    if reply.rc != 0:
        if reply.code == THROTTLED:
            # the function's reserved concurrency is 1 (row 13's second step): a throttled invoke is one that met a run of
            # the function, an alarm's own. The calls by hand would then run beside it; the read that shows a cut in progress
            # comes first
            say("trip: the invoke failed (%s): under its reserved concurrency the function runs one invoke at a time, so A RUN OF "
                "THE FUNCTION MAY BE UNDER WAY (an alarm's own). Read `status` below first; if the cut is not there, RUN THE FOUR "
                "CALLS BY HAND." % reply.code, err=True)
        else:
            say("trip: the invoke failed (%s). RUN THE FOUR CALLS BY HAND." % reply.code, err=True)
        # the manual stop's proof for the calls by hand: `status` follows a failed invoke as it follows a function error
        # (the runner is armed already, and the reads change nothing)
        trip_status(t)
        return EXIT_REFUSED
    why = invoke_verdict(reply.obj)
    if why:
        say("trip: %s. Look at `status` below; if the cut is not there, RUN THE FOUR CALLS BY HAND." % why, err=True)
        say(error_said(Path(call.args[-1]), "trip"), err=True)
    else:
        say("trip: the function ran. Its record is in the state directory.")
        say(trip_facts(Path(call.args[-1]), "trip"))
    rc = trip_status(t)
    if why:
        trip_failed(t)                                              # after the status: bookkeeping never hides it
    if capture is not None:                                         # last: a refusal here must not hide the status
        reply_file = t.state_dir / "replies" / "trip-reply.json"
        write_atomic(reply_file, dump(reply.obj).encode("ascii"), durable=True)
        capture_replies(t, [("lambda", "invoke", reply_file, "trip-reply.json"),
                            ("lambda", "invoke-payload", Path(call.args[-1]), "trip-record.json")], capture)
        say("trip: the reply and the function's record are copied, redacted, into %s" % capture)
    return EXIT_REFUSED if why else rc


def cmd_build_breaker(t: Twin) -> int:
    """The function's zip, built from sdv/cloud/breaker/breaker.py into the file TWIN_BREAKER_ZIP names: outside every work
    tree. No call is sent. What it prints is what `apply function` prints again and the function is held to."""
    if "TWIN_BREAKER_ZIP" not in t.n.v:
        refuse("input-unset", "TWIN_BREAKER_ZIP is not set: where the function's zip is written")
    target = Path(os.path.abspath(os.path.expanduser(t.n.v["TWIN_BREAKER_ZIP"])))
    if REDACT.in_a_work_tree(target):
        refuse("inside-a-work-tree", "the function's zip would lie inside a work tree: it is built outside every one (nothing was written)")
    try:
        source = BREAKER_SOURCE.read_bytes()
    except OSError:
        refuse("source-missing", "the function's source is not where twinctl reads it from (sdv/cloud/breaker/breaker.py)")
    data = zip_bytes(source)
    check_breaker_source(source)
    write_atomic(target, data)
    digest = hashlib.sha256(data).hexdigest()
    say("build-breaker: one entry (%s, %d bytes), stored, with a fixed time and mode: the same bytes on every build." % (ZIP_ENTRY, len(source)))
    say("the zip: %s" % target)
    say("sha256 %s" % digest)
    say("as the service reports a function's code (CodeSha256): %s" % code_sha256(digest))
    say("`twinctl apply function` prints this hash again; the approval covers it, and the function is held to it afterwards.")
    return EXIT_OK


# --- recover: a fact a reply gave, put back into the state from the reply itself

RECOVERABLE = {"certificate": ("iot", "create-certificate-from-csr"), "pull-certificate": ("iot", "create-certificate-from-csr")}
RECOVERABLE.update({"fleet-certificate-%d" % k: ("iot", "create-certificate-from-csr") for k in FLEET_CARS})      # as the twin's
# The fact each certificate's step records its id under, and the one it keeps an id under that a refused reply gave (the image transport
# adds the pull certificate beside the twin's data certificate, and the fleet each car's).
CERT_FACTS = {"certificate": ("certificate_id", UNCONFIRMED), "pull-certificate": ("pull_certificate_id", PULL_UNCONFIRMED)}
CERT_FACTS.update({"fleet-certificate-%d" % k: ("fleet_certificate_id_%d" % k, FLEET_UNCONFIRMED % k) for k in FLEET_CARS})


def _pem(text: Any) -> str:
    return "".join(text.split()) if isinstance(text, str) else ""


def reply_candidates(t: Twin, step_id: str) -> Tuple[Dict[str, str], int]:
    """What the replies of THIS state directory give for the step's create call: {a certificate's id: the PEM that same
    reply holds}, and how many reply files there are. Only a file the runner itself wrote (its name ends in the call
    and the step), only a reply that names a certificate of this account and region with its PEM, and no id the
    baseline already listed: that one was there before the twin."""
    service, op = RECOVERABLE[step_id]
    baseline = set(need_baseline(t).get("certificates", []))
    replies = t.state_dir / "replies"
    files = sorted(replies.glob("*-%s-%s-%s.json" % (service, op, step_id))) if replies.is_dir() else []
    found: Dict[str, str] = {}
    for path in files:
        try:
            reply = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(reply, dict):
            continue
        cert, arn, pem = reply.get("certificateId"), reply.get("certificateArn"), reply.get("certificatePem")
        if isinstance(cert, str) and re.fullmatch(r"[0-9a-f]{64}", cert) and arn == t.n.arn("iot", "cert/" + cert) and _pem(pem) \
                and cert not in baseline:
            found[cert] = str(pem)
    return found, len(files)


def cmd_recover(t: Twin, step_id: str, approve: Optional[str]) -> int:
    """THE WAY BACK FOR THE ONE FACT A REPLY GIVES AND THE STATE CAN LOSE: the certificate's id (a state.json put back
    from an older copy; a run that ended between the reply and its record). Without it every render that stands on the
    id is refused, on a live twin too. The id is NEVER TYPED: it is taken from a reply file the runner itself wrote
    under this state directory, and it is recorded only after the account showed exactly one certificate the replies
    name, with that reply's own PEM, and (when the state records the attachments as made) attached to the twin's thing.
    Printed and approved like a step; held to the caller and to the names like `apply`; it sends reads only."""
    step = t.step(step_id)
    if step_id not in RECOVERABLE:
        refuse("recover-not-this-step", "only the certificate's id is a fact a reply gives: no other step has anything to put back")
    if t.state.fact(CERT_FACTS[step_id][0]) is not None:
        refuse("nothing-to-recover", "the state holds the certificate's id: nothing is put back over it")
    if t.state.status(step_id) not in OURS:
        refuse("not-ours", "the state records nothing made for this step: nothing is put back for what was not made here")
    candidates, files = reply_candidates(t, step_id)
    if not candidates:
        refuse("no-reply-to-recover-from", "of %d reply file(s) of this step's create call in the state directory, none names a certificate "
               "of this account and region that the baseline lacks (a reply that was lost holds no id). By hand: `twinctl verify-gone` "
               "lists what the account holds beyond the baseline; what a lost create made is deleted there by hand, and `twinctl "
               "teardown %s` then takes the record back" % (files, step_id))
    # the thing the certificate is held to: the twin's, once the attachments are recorded; the pull thing's, once the pull
    # attachment is recorded and the names give one (the image transport); none otherwise
    car = re.fullmatch(r"fleet-certificate-([0-9])", step_id)
    if step_id == "certificate":
        thing, whose = (t.n.thing if t.state.status("attachments") in OURS else ""), "the twin's thing"
    elif car is not None:                                           # car k's certificate, held to car k's thing
        k = int(car.group(1))
        thing, whose = (t.n.fleet_thing(k) if t.state.status("fleet-attachments-%d" % k) in OURS else ""), "car %d's thing" % k
    else:
        thing, whose = (t.n.pull_thing if t.state.status("pull-attachment") in OURS else ""), "the pull thing"
    attached = bool(thing)
    reads = [R("iot", "describe-certificate", "--certificate-id", cert) for cert in sorted(candidates)]
    reads += [R("iot", "list-thing-principals-v2", "--thing-name", thing)] if attached else []
    rd = t.render(step, strict=False)
    digest = render_hash(t, rd, "recover", reads, {"replies": files, "pems": sorted(hashlib.sha256(_pem(p).encode("ascii", "replace")).hexdigest()
                                                                                    for p in candidates.values())})
    if not approved(t, step_id, "recover", digest, approve):
        say("recover %s (row %s): %d reply file(s) of this step's create call in the state directory name %d certificate(s) of this "
            "account and region that the baseline lacks." % (step_id, step.row, files, len(candidates)))
        say("%d read(s) of the account, and no call that changes it: describe-certificate for each%s. The id is put back into the state "
            "only when exactly one of them stands and holds the PEM its own reply holds%s; it is never typed."
            % (len(reads), (", list-thing-principals-v2 for %s" % whose) if attached else "",
               (", attached to %s (the state records the attachments as made)" % whose) if attached else ""))
        say("render sha256: %s" % digest)
        say("to go on, once the owner said yes to this: twinctl recover %s --approve %s:%s" % (step_id, step_id, digest))
        note_approval(t, step_id, "recover", digest, "shown")
        return EXIT_SHOWN
    need_baseline(t)
    require_caller(t)                                               # reads only: the runner is not armed
    note_approval(t, step_id, "recover", digest, "used")
    spend(t, step_id, "recover", digest)
    standing, own = [], []
    for cert in sorted(candidates):
        d = _policy_of(t.aws.read(R("iot", "describe-certificate", "--certificate-id", cert), "recover"), "certificateDescription")
        if d is None:
            continue
        standing.append(cert)
        if d.get("certificateId") == cert and d.get("certificateArn") == t.n.arn("iot", "cert/" + cert) and _pem(d.get("certificatePem")) == _pem(
                candidates[cert]):
            own.append(cert)
    if len(standing) != 1 or own != standing:
        refuse("recover-not-decided", "of the %d certificate(s) the replies name, %d stand in the account and %d of those hold their own "
               "reply's PEM: the id is put back only when exactly one stands and is its reply's own. Nothing was put back"
               % (len(candidates), len(standing), len(own)))
    cert = own[0]
    if attached:
        principals = t.aws.read(R("iot", "list-thing-principals-v2", "--thing-name", thing), "recover") or {}
        if not any(p.get("principal") == t.n.arn("iot", "cert/" + cert) for p in principals.get("thingPrincipalObjects", []) or []):
            refuse("recover-not-decided", "the state records the attachments as made, and the certificate the reply names is not attached "
                   "to %s: it is not shown to be the twin's own. Nothing was put back" % whose)
    t.state.learn(**{CERT_FACTS[step_id][0]: cert})
    t.refresh_literals()
    if t.state.status(step_id) in ("creating", "partial"):          # the create went through, as the account shows: read it again to prove it
        t.state.record(step_id, status="unverified", done=[0], sent=[0])
    say("recover %s: one certificate a reply of this state directory names stands in the account with that reply's own PEM%s. Its id "
        "is a fact of the state again, and a literal. `twinctl apply %s` reads the step again; `twinctl status` shows it."
        % (step_id, (", attached to %s" % whose) if attached else "", step_id))
    return EXIT_OK


def cmd_restore(t: Twin) -> int:
    """Render the three reverse calls, for the owner to run by hand. Refused while the breaker is not armed."""
    passed: Dict[str, str] = {}
    block = alarms_block(t, by_data=True, passed=passed)
    if block:
        refuse("restore-refused", block + ". A five-minute alarm is OK again by itself, with its actions enabled (the manual stop); an hour's is "
               "judged by its data since its change, once %d minutes of it can be read" % (WINDOW_S // 60))
    if passed and not twin_read_cut(t):
        refuse("restore-refused", "an alarm stands in ALARM and the twin is not read as cut (the rule enabled, or a certificate not INACTIVE): "
               "the cut did not hold, and nothing is made live over it. `twinctl trip`, then `twinctl status`")
    n = t.n
    cert, arn = _cert(t)
    if cert is None or arn is None:
        refuse("render-provisional", "the state holds no certificate: there is nothing to restore")
    named_gone(t)                                                   # no restore on a breaker that names what is gone
    calls, proofs = restore_calls(n, cert, arn, car_policies(t, 0)[1:])
    # one attach for each set car, car k's policy to its certificate, and NEVER a fleet certificate
    # made ACTIVE: after a restore each fleet-active-k runs again, by its own approval and its pre
    for k in fleet_set(t):
        _car_cert, car_arn = _fleet_cert(t, k)
        if car_arn is None:
            refuse("render-provisional", "the state holds no certificate of car %d, which is in the breaker's set: `twinctl recover "
                   "fleet-certificate-%d` puts it back" % (k, k))
        for policy in car_policies(t, k):
            calls.append(W("iot", "attach-policy", "--policy-name", policy, "--target", car_arn))
            proofs.append(R("iot", "list-attached-policies", "--target", car_arn))
    path = write_calls(t, "restore.txt", [c for pair in zip(calls, proofs) for c in pair])
    note_passed(t, "restore", passed)
    say("restore: every breaker alarm %s with its actions enabled. The owner runs these %s, each read before the next, then `twinctl status`:"
        % ("is in OK or INSUFFICIENT_DATA, but %s, let pass by the data since (above; the state's log holds the reason)," % ", ".join(sorted(passed))
           if passed else "is in OK or INSUFFICIENT_DATA", "four" if len(car_policies(t, 0)) > 1 else "three"))
    if any(t.state.status("fleet-certificate-%d" % k) in OURS for k in FLEET_CARS):
        say("and one call for each fleet car of the set, one more for a second policy it carries. No fleet certificate is made ACTIVE "
            "here: `twinctl apply fleet-active-k` does that, by its own approval and its checks")
    if breaker_pull(t):
        say("the pull certificate stays INACTIVE: `twinctl apply pull-active` alone brings it back")
    for call, proof in zip(calls, proofs):
        say("  run:   aws " + shlex.join(call.argv()))
        say("  proof: aws " + shlex.join(proof.argv()))
    say("as lines to run, unredacted: %s" % path)
    return EXIT_OK


def budget_printed_since(t: Twin) -> bool:
    """A render of the budget was printed (approvals.jsonl's `shown`) at or after the step's last record, or with no record at
    all: the owner's line of budget-by-hand.txt may have run since, and the budget may stand although nothing records it."""
    at = str(t.state.data["steps"].get("budget", {}).get("at", ""))
    return any(e.get("step") == "budget" and e.get("mode") == "apply" and e.get("event") == "shown" and not e.get("rehearsal")
               and str(e.get("at", "")) >= at for e in approvals(t))


def e3_gone(t: Twin) -> int:
    """verify-gone's reads of both budget steps, by name and never listed (the policy grants no read of any other budget); the count of what is
    found or not settled. The budget first, as the owner removes it first (teardown's words). The budget is read while it is on
    record, or while a render of it was printed since its last record (the owner's line may have run); read and not found, it is
    recorded deleted, and a later run reads it no more; denied, it is NOT settled. The managed policy is read while it is
    on record; its own reads denied (attached no more: it grants the role nothing) or not found, it is gone, and recorded deleted
    once the budget is settled. While the budget is not settled the policy is not recorded, so that a read of the budget, the policy
    attached again, still finds the policy."""
    found = 0
    settled = True
    for sid in ("budget", "operator-budget-policy"):
        if sid not in t.by_id:
            continue
        status = t.state.status(sid)
        printed = sid == "budget" and budget_printed_since(t)
        if status in ("absent", "deleted") and not printed:
            if status == "deleted":
                say("  by name   %-22s deleted (read as gone before; not read again)" % sid)
            continue
        denied = False
        try:
            present, _diffs = e3_observe(t, t.render(t.step(sid), strict=False))
        except _Denied:
            present, denied = False, True
        except TwinError as e:
            say("  by name   %-22s not read (%s)" % (sid, e.name), err=True)
            found += 1
            settled = settled and sid != "budget"
            continue
        if present:
            say("  by name   %-22s FOUND" % sid)
            found += 1
            settled = settled and sid != "budget"
        elif sid == "budget" and denied:
            say("  by name   %-22s not read (denied): NOT settled%s" % (sid, (": printed and never read back (the owner's line may have run; "
                                                                           "attach operator-budget-policy to read it)") if status in
                                                                          ("absent", "deleted") else ": attach operator-budget-policy to read it"))
            found += 1
            settled = False
        elif sid == "budget":
            say("  by name   %-22s not found; recorded deleted" % sid)
            record_deleted(t, sid)
        else:
            words = "not read (denied): not attached to the operator role, which then reads nothing of it" if denied else "not found"
            say("  by name   %-22s %s%s" % (sid, words, "; recorded deleted" if settled else "; not recorded while the budget is not settled"))
            if settled:
                record_deleted(t, sid)
    return found


def cmd_verify_gone(t: Twin, step_id: Optional[str]) -> int:
    """Read-only. Passes only when nothing recorded is found by name, no listing holds a name the baseline lacks, and
    the tag query is empty."""
    if step_id and t.step(step_id).kind != "resource":
        refuse("step-not-a-resource", "verify-gone reads what the state records as made here, and this step is no resource the driver "
               "makes (an action, a role the owner makes, a log group that was adopted, the shadows, whose check is in teardown): "
               "it would be called gone on no read")
    baseline = need_baseline(t)
    steps = [t.step(step_id)] if step_id else [s for s in t.steps if s.kind == "resource"]
    found = 0
    for step in steps:
        if step.kind != "resource":
            continue
        if t.state.status(step.id) == "absent" and not step_id:
            continue
        try:
            rd = t.render(step, strict=False)
            if not rd.built.reads:
                # No read at all: a certificate whose id the state does not hold, a render on a value the state lost. "Not
                # found" would be the word of no read; a step the state records as made is then
                # not settled, and nothing is recorded as deleted. The listings are what see such a resource.
                unsettled = t.state.status(step.id) in OURS
                say("  by name   %-22s no read: the state holds no id to read it by%s"
                    % (step.id, "; it records the step as made, so this is NOT settled" if unsettled else ""))
                found += 1 if unsettled else 0
                continue
            present, _diffs = observe(t, rd)
        except TwinError as e:
            say("  by name   %-22s not read (%s)" % (step.id, e.name), err=True)
            found += 1
            continue
        say("  by name   %-22s %s" % (step.id, "FOUND" if present else (NOT_LIVE if step.id in GO_LIVE else "not found")))
        if present:
            found += 1
        elif t.state.status(step.id) == "deleting":
            record_deleted(t, step.id)
    found += 0 if step_id else e3_gone(t)
    extra = 0
    for key in sorted({s.listing for s in steps if s.listing}):
        call, names = listing_of(key)
        listed = names(t.aws.read(call, "verify-gone") or {})
        new = sorted(set(listed) - set(baseline.get(key, [])))
        say("  listing   %-22s %d name(s), %d not in the baseline" % (key, len(listed), len(new)))
        extra += len(new)
    tagged = 0
    if not step_id:
        got = t.aws.read(c_tagged(t), "verify-gone") or {}
        tagged = len(got.get("ResourceTagMappingList", []) or [])
        say("  tag query %-22s %d resource(s)" % ("", tagged))
    if found or extra or tagged:
        say("verify-gone: NOT gone: %d found by name, %d name(s) the baseline lacks, %d tagged." % (found, extra, tagged), err=True)
        return EXIT_REFUSED
    say("verify-gone: gone. A named shadow is seen by none of these three (its check is in teardown, before the thing); metric history "
        "and the account's event trail remain and cannot be deleted.")
    return EXIT_OK


# --- spend: the twin-only budget's spend against the monthly cap, read only

CAP = decimal.Decimal(str(DECIDED_CAP_USD))
CENT, TENTH = decimal.Decimal("0.01"), decimal.Decimal("0.1")


def utc_today() -> datetime.date:
    """Today in UTC: the month spend reads is the one it falls in (Cost Explorer's dates are UTC)."""
    return datetime.datetime.now(datetime.timezone.utc).date()


def month_of(day: datetime.date) -> Tuple[datetime.date, datetime.date]:
    """The month `day` falls in, as Cost Explorer's [Start, End): its first day and the next month's first (End is exclusive, the
    model's documentation; an End after today is taken to give the month to date: INFERRED, not read)."""
    start = day.replace(day=1)
    return start, (start.replace(year=start.year + 1, month=1) if start.month == 12 else start.replace(month=start.month + 1))


def usd(amount: decimal.Decimal) -> str:
    """An amount in dollars and cents, CUT to its cents (never rounded up past a band's edge that the verdict did not reach); a cut
    to zero is US$0.00, never US$-0.00."""
    cut = amount.quantize(CENT, rounding=decimal.ROUND_DOWN)
    return "US$%s" % (cut.copy_abs() if cut == 0 else cut)


def share(amount: decimal.Decimal) -> str:
    return "%s %%" % (amount * 100 / CAP).quantize(TENTH, rounding=decimal.ROUND_DOWN)


def spend_verdict(actual: decimal.Decimal) -> str:
    """spend's verdict: the band the actual stands in, of SPEND_BANDS' per cent of the cap (design values)."""
    at = actual * 100 / CAP
    return "verdict: " + VERDICTS[sum(1 for band in SPEND_BANDS if at >= band)]


def money(obj: Any, what: str, form: "re.Pattern[str]" = DECIMAL_TEXT) -> decimal.Decimal:
    """An amount of a reply in USD as a decimal: refused by name when it holds no amount, its unit is not USD, or its amount
    is no decimal string of `form` (DECIMAL_TEXT, Budgets'; COST_TEXT, Cost Explorer's) or of a trillion dollars or more (nothing
    printed)."""
    if not isinstance(obj, dict):
        refuse("spend-amount-malformed", "%s holds no amount; nothing is concluded" % what)
    if _policy_of(obj, "Unit") != "USD":
        refuse("spend-not-usd", "%s is not given in USD: no amount of another currency is held to the cap (the unit is not printed); "
               "nothing is concluded" % what)
    amount = _policy_of(obj, "Amount")
    if not isinstance(amount, str) or not form.fullmatch(amount) or decimal.Decimal(amount).adjusted() >= AMOUNT_MAX_DIGITS:
        refuse("spend-amount-malformed", "%s is not a decimal string of an amount (the amount is not printed); nothing is concluded" % what)
    return decimal.Decimal(amount)


def utc_words(value: Any) -> str:
    """A time of the reply in UTC, from the CLI's timestamp (ISO 8601, its default form; or seconds)."""
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            at = datetime.datetime.fromtimestamp(value, datetime.timezone.utc)
        elif isinstance(value, str):
            at = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
            at = at.replace(tzinfo=datetime.timezone.utc) if at.tzinfo is None else at.astimezone(datetime.timezone.utc)
        else:
            return "not given"
    except (ValueError, OverflowError, OSError):
        return "not in a form twinctl reads (not printed)"
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


def cmd_spend(t: Twin) -> int:
    """READ-ONLY: the caller, the budget, and Cost Explorer's month by service under the tag; nothing else. Every line through the
    printer: no account, no budget's or policy's name, no address, no ARN. The amounts are the account's spend, never a figure of
    the system."""
    if "budget" not in t.by_id or t.state.status("budget") != "verified":
        refuse("budget-not-verified", "the step budget is not recorded as verified (TWIN_BUDGET=1, `twinctl apply budget` and its approval "
               "read it back): no spend is read of a budget that was not held to its render; nothing was sent")
    rd = t.render(t.step("budget"), strict=False)
    if render_hash(t, rd, "apply", [c_create_budget(t, rd.render)]) != t.state.data["steps"]["budget"].get("render"):
        # the hash `apply budget` would print now is not the one the budget was approved under (a template, a name or the
        # notice address moved): its alerts and subscribers are not read here, so nothing of it is said to be as rendered
        refuse("budget-render-moved", "the budget's render is not the one it was approved under: `twinctl apply budget` prints it again, "
               "and its approval reads the budget back whole; nothing was sent")
    require_caller(t)
    budget = _policy_of(t.aws.read(c_budget(t), "spend"), "Budget")
    if not isinstance(budget, dict):
        refuse("budget-not-found", "the budget is not found, or its reply holds no budget: nothing is concluded")
    diffs = budget_fields(rd.render, budget)
    if diffs:
        refuse("budget-differs", "the budget reads otherwise than its render in: %s (no value is printed): `twinctl apply budget` reads it "
               "whole; nothing is concluded from its amounts" % ", ".join(diffs))
    calculated = budget.get("CalculatedSpend")
    actual = money(_policy_of(calculated, "ActualSpend"), "the budget's actual spend") if isinstance(calculated, dict) else None
    forecast = (money(calculated["ForecastedSpend"], "the budget's forecast")
                if isinstance(calculated, dict) and calculated.get("ForecastedSpend") is not None else None)
    start, end = month_of(utc_today())
    cost = t.aws.read(c_cost(t, start.isoformat(), end.isoformat()), "spend") or {}
    if cost.get("NextPageToken"):
        # get-cost-and-usage has no paginator in the CLI's data (2.35.1): the CLI follows no page of it, and neither does the driver
        refuse("listing-incomplete", "ce get-cost-and-usage answered one page and says there is more (NextPageToken): half a listing is "
               "not judged; the reply is in the state directory")
    by: Dict[str, decimal.Decimal] = {}
    for period in cost.get("ResultsByTime") or []:
        for group in (period.get("Groups") or []) if isinstance(period, dict) else []:
            keys = group.get("Keys") if isinstance(group, dict) else None
            service = str(keys[0]) if isinstance(keys, list) and keys else "(no service named)"
            by[service] = by.get(service, decimal.Decimal(0)) + money(_policy_of(group, "Metrics", COST_METRIC), "a service's cost under the tag",
                                                                      COST_TEXT)
    approved_render = str(t.state.data["steps"]["budget"].get("render", ""))[:12]
    say("budget: read, as rendered (step budget verified; approved render %s)" % approved_render)
    say("period: %s, monthly; the cap %s (S10)" % (start.strftime("%Y-%m"), usd(CAP)))
    say("actual: %s" % ("%s (%s of the cap)" % (usd(actual), share(actual)) if actual is not None else "none given (Budgets has computed none yet)"))
    say("forecast: %s" % (usd(forecast) if forecast is not None else "none given"))
    # Budget.LastUpdatedTime is "The last time that you updated this budget" (the Budgets model, 2.35.1), and no member of
    # the reply says when the amounts were computed
    say("budget last changed at: %s (Budgets gives no time for its amounts: it follows billing data at least once a day, so the actual "
        "lags the spend)" % utc_words(budget.get("LastUpdatedTime")))
    say("under the tag, by service, month to date (Cost Explorer): %s" % (", ".join("%s: %s" % (s, usd(by[s])) for s in sorted(by)) or "none"))
    say("services of the twin not seen under the tag: %s" % (", ".join(s for s in TWIN_SERVICES if s not in by) or "none"))
    say(spend_verdict(actual) if actual is not None else "verdict: none (no actual given)")
    return EXIT_OK


# --- push (the image transport): an image into the twin's repository by digest, its config digest proved first

APP_VERSION = re.compile(r"[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
INDEX_TYPES = ("application/vnd.oci.image.index.v1+json", "application/vnd.docker.distribution.manifest.list.v2+json")
MANIFEST_TYPES = ("application/vnd.oci.image.manifest.v1+json", "application/vnd.docker.distribution.manifest.v2+json")
SAVED_BLOB_MAX = 4 << 20                        # a manifest or a config is a few kilobytes; a layer is never read (as sdv/arm64's reader)
DOCKER_TIMEOUT = 1800
# What `status` says of a push the state records that is not `pushed`
PUSH_SAID = {"sending": "sending: it was sent, and how it ended is not known; the repository's image listing says whether it stands",
             "unverified": "unverified: its read-back did not give the store ID; the repository's image listing says what stands under the tag"}
# A release statement's push (`push --statement`). Its tag is the statement's own sequence, in at least four digits, under the
# prefix of its kind: sign_release.py keeps one ledger per key and kind, so a release's and a test statement's sequences may meet, and each
# kind has its own prefix (each tag is used once and never moved; a rollback is a newer statement).
# Both kinds lie in sdv-twin/releases. Its lifecycle rule counts the test- tags alone: no release statement expires (releases-lifecycle)
STATEMENT_TAGS = {"release": "rel-%04d", "test": "test-%04d"}
STATEMENT_FORMAT = "sdv-ota-release/1"          # release.py's STATEMENT_ID
STATEMENT_MAX_BYTES = 4096                      # release.py's MAX_BYTES
SIGNATURE_BYTES = 64                            # an Ed25519 signature (release.py's SIG_BYTES)
SEQUENCE_MAX = 2 ** 53 - 1                      # release.py's SEQUENCE_MAX
STATEMENT_LAYERS_MAX = 4                        # ota_lite.py's: the board reads 1 to 4 layers
STATEMENT_FILES = ("statement.json", "statement.sig")
SIGNATURE_FILE = "statement.sig"                # sign_release.py's SIGNATURE_FILE, beside the statement in its --out directory


def docker_path(prefix: Sequence[str], path: Path) -> str:
    """A local directory as the docker the prefix runs sees it: WSL's (a prefix whose first word is wsl or wsl.exe) sees a drive
    path X:\\... as /mnt/x/...; any other docker, the path as it is."""
    p = os.path.abspath(str(path))
    if prefix and os.path.basename(prefix[0]).lower() in ("wsl", "wsl.exe") and re.match(r"^[A-Za-z]:[\\/]", p):
        return "/mnt/" + p[0].lower() + p[2:].replace("\\", "/")
    return p


def docker_run(argv: List[str], what: str) -> None:
    """One docker command, its words not printed (a push's and a tag's name the registry, which holds the account)."""
    try:
        done = subprocess.run(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, timeout=DOCKER_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as e:
        refuse("docker-failed", "%s could not be run to its end (%s; the --docker prefix names the command)" % (what, type(e).__name__))
    if done.returncode != 0:
        refuse("docker-failed", "%s exited %d (nothing of docker's words is printed: they name the registry)" % (what, done.returncode))


def other_names(prefix: List[str], store_id: str, ref: str) -> List[str]:
    """The names the image the store ID names has besides the registry's reference, by `docker image inspect` (its RepoTags; nothing
    of docker's words is printed: a name may hold the registry). `docker rmi <ref>` removes an image whose only name it is."""
    try:
        done = subprocess.run(prefix + ["image", "inspect", store_id], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              stdin=subprocess.DEVNULL, timeout=DOCKER_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as e:
        refuse("docker-failed", "docker image inspect could not be run to its end (%s; the --docker prefix names the command)" % type(e).__name__)
    if done.returncode != 0:
        refuse("docker-failed", "docker image inspect of the store ID exited %d (nothing of its words is printed)" % done.returncode)
    try:
        doc = json.loads(done.stdout.decode("utf-8"))
        tags = doc[0].get("RepoTags") or []
        if len(doc) != 1 or not isinstance(tags, list):
            raise TypeError
    except (UnicodeDecodeError, ValueError, KeyError, IndexError, TypeError, AttributeError):
        refuse("docker-failed", "docker image inspect of the store ID gave no one image's names in their form: nothing was tagged or sent")
    return [str(x) for x in tags if str(x) != ref]


def proved_config(prefix: List[str], store_id: str, keep: Optional[Dict[str, bytes]] = None) -> Tuple[str, Dict[str, Any]]:
    """The config digest and the config of the image the store ID names, from a `docker save` stream, as sdv/arm64's reader proves
    one: the blob of the store ID hashes to it and is ONE platform's manifest (an index is refused: the push would send it and
    its attestations), and the config blob hashes to the digest the manifest names. `keep`, given, receives every blob the save
    stream held (a statement's push reads its layers from them)."""
    blobs: Dict[str, bytes] = {}
    try:
        p = subprocess.Popen(prefix + ["save", store_id], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    except OSError as e:
        refuse("docker-failed", "docker save could not be run (%s; the --docker prefix names the command)" % type(e).__name__)
    assert p.stdout is not None
    try:
        with tarfile.open(fileobj=p.stdout, mode="r|") as tf:
            for m in tf:
                if m.isreg() and m.name.startswith("blobs/sha256/") and m.size <= SAVED_BLOB_MAX:
                    f = tf.extractfile(m)
                    if f is not None:
                        blobs["sha256:" + m.name.rsplit("/", 1)[1]] = f.read()
        for _chunk in iter(lambda: p.stdout.read(1 << 20), b""):   # type: ignore[union-attr]
            pass
    except (tarfile.TarError, OSError):
        blobs = {}
    finally:
        rc = p.wait(timeout=DOCKER_TIMEOUT)
    if rc != 0:
        refuse("docker-failed", "docker save of the store ID exited %d (nothing of its words is printed)" % rc)
    if keep is not None:
        keep.update(blobs)

    def blob(digest: Any) -> Any:
        raw = blobs.get(str(digest))
        if raw is None or "sha256:" + hashlib.sha256(raw).hexdigest() != digest:
            refuse("save-stream-unreadable", "the save stream holds no blob that hashes to a digest it names: nothing was tagged or sent")
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            refuse("save-stream-unreadable", "a blob of the save stream that a digest names is no JSON: nothing was tagged or sent")

    manifest = blob(store_id)
    kind = manifest.get("mediaType") if isinstance(manifest, dict) else None
    if kind in INDEX_TYPES or (isinstance(manifest, dict) and "manifests" in manifest):
        refuse("store-id-names-an-index", "the store ID names an image index, not one platform's manifest: a push sends what it names, "
               "and a pulling host proves one manifest's config (build with --provenance=false --sbom=false, or give the platform "
               "manifest's ID); nothing was tagged or sent")
    if kind not in MANIFEST_TYPES or not isinstance(manifest.get("config"), dict):
        refuse("save-stream-unreadable", "the store ID names no single-platform image manifest: nothing was tagged or sent")
    digest = str(manifest["config"].get("digest"))
    config = blob(digest)
    if not isinstance(config, dict):
        refuse("save-stream-unreadable", "the manifest's config is no JSON object: nothing was tagged or sent")
    return digest, config


def docker_login(t: Twin, prefix: List[str], config_dir: Path) -> None:
    """`aws ecr get-login-password` piped into `docker --config <config_dir> login --username AWS --password-stdin <registry>`: the
    password goes by the pipe between the two processes, on no argv, into no reply file and through no line of this process; the
    only file that holds it is docker's own in that directory, which cmd_push removes."""
    n = t.n
    cli = t.aws.exe + list(c_login_password().argv()) + ["--region", n.region, "--profile", n.profile, "--no-cli-pager"]
    login = prefix + ["--config", docker_path(prefix, config_dir), "login", "--username", "AWS", "--password-stdin", n.registry]
    try:
        source = subprocess.Popen(cli, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
        try:
            sink = subprocess.Popen(login, stdin=source.stdout, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        finally:
            if source.stdout is not None:
                source.stdout.close()
        docker_rc, cli_rc = sink.wait(timeout=DOCKER_TIMEOUT), source.wait(timeout=DOCKER_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as e:
        refuse("login-failed", "the CLI's get-login-password or docker login could not be run to its end (%s)" % type(e).__name__)
    if cli_rc != 0:
        refuse("login-failed", "the CLI's get-login-password exited %d (nothing of its words is printed)" % cli_rc)
    if docker_rc != 0:
        refuse("login-failed", "docker login exited %d (nothing of its words is printed)" % docker_rc)


def cmd_push(t: Twin, app: Optional[str], version: Optional[str], arch: Optional[str], store_id: str, config_digest: Optional[str],
             docker: str, approve: Optional[str], statement: Optional[str] = None) -> int:
    """An image into sdv-twin/<app> under the tag <version>-<arch>, printed and approved like a step. Then: the config digest proved
    from the save stream (an index refused), the store ID tagged, a login whose password goes by a pipe into a temporary docker
    directory, the push, the tag and the directory removed whatever happened, the registry's digest for the tag read back and held to
    the store ID, and the push recorded (tag, manifest digest, config digest). With `statement`, a release statement's push
    (cmd_push_statement), which takes none of the app's four arguments."""
    if statement is not None:
        if (app, version, arch, config_digest) != (None, None, None, None):
            refuse("push-form", "--statement takes none of --app, --version, --arch and --config-digest: the statement names its app, and "
                   "its tag is its own sequence")
        return cmd_push_statement(t, statement, store_id, docker, approve)
    if app is None or version is None or arch is None or config_digest is None:
        refuse("push-form", "an app's push takes --app, --version, --arch and --config-digest, each; a statement's takes --statement")
    n = t.n
    if app not in ECR_APPS:
        refuse("push-app-unknown", "the app is not one of the twin's repositories (ECR_APPS)")
    if not APP_VERSION.fullmatch(version):
        refuse("push-version-invalid", "the version is not X.Y.Z")
    if not DIGEST.fullmatch(store_id) or not DIGEST.fullmatch(config_digest):
        refuse("push-digest-invalid", "the store ID and the config digest are each sha256: and 64 lower-case hex digits")
    if t.state.status("ecr-repository") != "created":
        refuse("push-needs-repository", "the step ecr-repository is not recorded as made and proven (TWIN_ECR=1, then apply ecr-repository): "
               "there is no repository to push to")
    try:
        prefix = shlex.split(docker)
    except ValueError:
        prefix = []
    if not prefix:
        refuse("push-docker-invalid", "--docker names no command")
    repo, tag = "%s/%s" % (ECR_NAMESPACE, app), "%s-%s" % (version, arch)
    ref = "%s/%s:%s" % (n.registry, repo, tag)
    calls = [c_login_password(), c_image_by_tag(repo, tag)]
    rd = t.render(Step("push", "B4", "an image into the twin's repository", lambda t, r: Built(calls), None, kind="other"))
    digest = render_hash(t, rd, "push", calls, {"repository": repo, "tag": tag, "store_id": store_id, "config_digest": config_digest,
                                                "docker": prefix})
    if not approved(t, "push", "push", digest, approve):
        say("push (row B4): %s:%s, the image by its store ID; its config digest is proved from the save stream first" % (repo, tag))
        for what, value in (("repository", repo), ("tag", tag), ("store ID", store_id), ("config digest", config_digest),
                            ("docker", shlex.join(prefix))):
            say("  %s: %s" % (what, value))
        say("%d call(s) of the CLI (the password goes by a pipe into docker's stdin; docker's save, tag, login, push and rmi are not "
            "the CLI's):" % len(calls))
        show_calls(calls)
        say("render sha256: %s" % digest)
        say("to go on, once the owner said yes to this push: twinctl push --app %s --version %s --arch %s --store-id %s --config-digest %s "
            "--docker %s --approve push:%s" % (app, version, arch, store_id, config_digest, shlex.quote(docker), digest))
        note_approval(t, "push", "push", digest, "shown")
        return EXIT_SHOWN
    require_operator(t)
    note_approval(t, "push", "push", digest, "used")
    proved, config = proved_config(prefix, store_id)
    if proved != config_digest:
        refuse("config-digest-differs", "the image the store ID names has another config digest than the one given: nothing was tagged or sent")
    if config.get("architecture") != arch or config.get("os") != "linux":
        refuse("image-not-the-arch", "the image the store ID names is not linux/%s: nothing was tagged or sent" % arch)
    if not other_names(prefix, store_id, ref):
        # the tag goes by `docker rmi <ref>` after the push, and in the `finally` after a login or a push that failed; an
        # image whose only name that is goes with it (one loaded or built with no name), pushed or not
        refuse("push-image-unnamed", "the image the store ID names has no name of its own (docker image inspect gives it none but the "
               "registry's reference): the tag is removed after the push by `docker rmi`, which would remove the image with it. Give it "
               "a name first (docker tag <store ID> <a local name>); nothing was tagged or sent")
    return pushed_by_tag(t, prefix, store_id, repo, tag, ref, digest, {"config_digest": proved})


def pushed_by_tag(t: Twin, prefix: List[str], store_id: str, repo: str, tag: str, ref: str, digest: str, facts: Dict[str, Any]) -> int:
    """The part of a push after its proofs, the app's and a statement's alike: the approval spent, the tag, the login, the push on
    record before it is sent (with `facts`), the push, the tag and the directory removed, the read-back."""
    key = "%s:%s" % (repo, tag)
    # the approval is spent here, by the first thing done under it, as cmd_apply spends after its reads: a push refused by the
    # save stream's proof or for the image's want of a name sent and tagged nothing, and its printing still stands
    spend(t, "push", "push", digest)
    tagged, config_dir = False, None
    try:
        docker_run(prefix + ["tag", store_id, ref], "docker tag")
        tagged = True
        config_dir = Path(tempfile.mkdtemp(prefix="twinctl-docker-"))
        if REDACT.in_a_work_tree(config_dir / "x"):
            refuse("inside-a-work-tree", "the temporary docker directory would lie inside a work tree (TMPDIR): nothing was sent")
        docker_login(t, prefix, config_dir)
        # ON RECORD BEFORE IT IS SENT, AND IT STAYS THERE HOWEVER IT ENDED (cmd_apply's rule for a create): a push that ended in
        # an error, or whose read-back failed or gave another digest, may have put the image, and the state then still knows of it
        t.state.data.setdefault("pushes", {})[key] = dict({"tag": tag, "store_id": store_id}, **facts, status="sending", at=now())
        t.state.save()
        try:
            docker_run(prefix + ["--config", docker_path(prefix, config_dir), "push", ref], "docker push")
        except TwinError as e:
            refuse(e.name, "%s; the push stays on record as sent (`sending`): one that ended in an error may still have put the image, "
                   "and `twinctl status` lists it" % e.detail)
    finally:
        if config_dir is not None:
            shutil.rmtree(str(config_dir), ignore_errors=True)
            if config_dir.exists():
                say("push: the temporary docker directory could not be removed; it holds the registry's login: remove it by hand (%s)"
                    % config_dir, err=True)
        if tagged:
            try:
                docker_run(prefix + ["rmi", ref], "docker rmi")
            except TwinError as e:
                say("push: the local tag could not be removed (%s): it names the registry; remove it by hand" % e.detail, err=True)
    record = t.state.data["pushes"][key]
    try:
        got = t.aws.read(c_image_by_tag(repo, tag), "push") or {}
    except TwinError:
        record.update(status="unverified", at=now())                # a read that failed is no read-back: on record, unverified
        t.state.save()
        raise
    details = [d for d in got.get("imageDetails", []) or [] if isinstance(d, dict)]
    pushed = details[0].get("imageDigest") if len(details) == 1 else None
    if pushed != store_id:
        record.update(status="unverified", at=now())
        t.state.save()
        refuse("pushed-digest-differs", "the registry's manifest digest for the tag is not the store ID: the tag %s stands in the repository "
               "with another digest, or with none the read shows (the repository is IMMUTABLE: the image is deleted by hand, "
               "sdv/cloud/README.md, before the tag is pushed again); the push stays on record as `unverified`" % tag)
    record.update(manifest_digest=pushed, status="pushed", at=now())
    t.state.save()
    say("push: %s:%s pushed; the registry's manifest digest is the store ID; recorded." % (repo, tag))
    return EXIT_OK


# --- push --statement: a release statement's image into sdv-twin/releases under its own sequence

def read_statement(path: str) -> Tuple[bytes, Dict[str, Any]]:
    """The statement file's bytes and its object, held to what the push stands on (the board verifies the rest): a regular file
    of at most STATEMENT_MAX_BYTES, UTF-8 JSON, one object, in the canonical encoding release.py signs (which a key given twice
    fails), of the format sdv-ota-release/1, its sequence an integer from 1 to 2^53-1 (never a bool or a float), `test` true or absent, the image_id
    and the app in their forms (the app one of ECR_APPS), arch arm64. Nothing of its content is printed in a refusal."""
    p = Path(path)
    if not p.is_file():
        refuse("statement-unreadable", "the statement file is not there, or no regular file")
    try:
        with open(str(p), "rb") as f:
            data = f.read(STATEMENT_MAX_BYTES + 1)
    except OSError as e:
        refuse("statement-unreadable", "the statement file cannot be read (%s)" % (e.strerror or type(e).__name__))
    if len(data) > STATEMENT_MAX_BYTES:
        refuse("statement-invalid", "the statement is over %d bytes" % STATEMENT_MAX_BYTES)
    try:
        v = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        refuse("statement-invalid", "the statement is no UTF-8 JSON")
    if not isinstance(v, dict):
        refuse("statement-invalid", "the statement is not one JSON object")
    if json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii") != data:
        refuse("statement-invalid", "the statement is not in the canonical encoding that is signed (sorted keys, compact, ASCII, no "
               "newline): the file sign_release.py wrote is pushed as it is")
    if v.get("statement") != STATEMENT_FORMAT:
        refuse("statement-invalid", "the statement is not of the format %s" % STATEMENT_FORMAT)
    seq = v.get("sequence")
    if type(seq) is not int or not 1 <= seq <= SEQUENCE_MAX:
        refuse("statement-invalid", "the statement's sequence is no integer from 1 to 2^53-1")
    if "test" in v and v["test"] is not True:
        refuse("statement-invalid", "the statement's test is not true (a release carries none)")
    if not isinstance(v.get("image_id"), str) or not DIGEST.fullmatch(v["image_id"]):
        refuse("statement-invalid", "the statement's image_id is not sha256: and 64 lower-case hex digits")
    if not isinstance(v.get("app"), str) or v["app"] not in ECR_APPS:
        refuse("statement-invalid", "the statement's app is not a name in its form, or has no repository of the twin's (ECR_APPS): a tag "
               "of releases would be used up for nothing")
    if v.get("arch") != "arm64":
        refuse("statement-invalid", "the statement's arch is not arm64")
    return data, v


def read_signature(path: str) -> bytes:
    """The statement.sig beside the statement file (sign_release.py writes both into one directory): a regular file of
    SIGNATURE_BYTES bytes. Held byte for byte to the image's signature, never verified: the board verifies."""
    p = Path(path).parent / SIGNATURE_FILE
    if not p.is_file():
        refuse("statement-unreadable", "the statement's signature (%s beside the statement file, as sign_release.py writes it) is not "
               "there, or no regular file" % SIGNATURE_FILE)
    try:
        with open(str(p), "rb") as f:
            sig = f.read(SIGNATURE_BYTES + 1)
    except OSError as e:
        refuse("statement-unreadable", "the statement's signature cannot be read (%s)" % (e.strerror or type(e).__name__))
    if len(sig) != SIGNATURE_BYTES:
        refuse("statement-invalid", "the statement's signature beside it is not %d bytes" % SIGNATURE_BYTES)
    return sig


def statement_kind(st: Dict[str, Any]) -> str:
    return "test" if st.get("test") is True else "release"


def statement_tag(st: Dict[str, Any]) -> str:
    """The statement's tag in sdv-twin/releases: its kind's prefix and its own sequence, in at least four digits (rel-0007,
    test-0001)."""
    return STATEMENT_TAGS[statement_kind(st)] % st["sequence"]


def statement_in_save(blobs: Dict[str, bytes], store_id: str) -> Tuple[bytes, bytes]:
    """(statement.json, statement.sig) from the statement image's layers in its save stream, as the board reads them
    (ota_lite.statement_from_blobs): 1 to STATEMENT_LAYERS_MAX layers, each in the save and hashing to its digest, and across them
    exactly one regular file of each name at a layer's root ('./' allowed) and NOTHING ELSE but the root's own directory entry
    (a key, a ledger or a docker config beside them would go into ECR); the signature SIGNATURE_BYTES long."""
    manifest = json.loads(blobs[store_id].decode("utf-8"))           # proved_config held it to one platform's manifest
    layers = manifest.get("layers")
    if not isinstance(layers, list) or not 1 <= len(layers) <= STATEMENT_LAYERS_MAX:
        refuse("statement-image-unreadable", "the statement image has not 1 to %d layers: nothing was tagged or sent" % STATEMENT_LAYERS_MAX)
    found: Dict[str, List[bytes]] = {name: [] for name in STATEMENT_FILES}
    for layer in layers:
        digest = layer.get("digest") if isinstance(layer, dict) else None
        raw = blobs.get(str(digest))
        if raw is None or "sha256:" + hashlib.sha256(raw).hexdigest() != digest:
            refuse("statement-image-unreadable", "a layer of the statement image is not in its save stream, or does not hash to its "
                   "digest: nothing was tagged or sent")
        members: List[Tuple[str, bool, bytes]] = []
        try:
            with tarfile.open(fileobj=io.BytesIO(raw), mode="r:*") as tf:
                for m in tf:
                    name = m.name[2:] if m.name.startswith("./") else m.name
                    if name == "." and m.isdir():
                        continue
                    if name not in found:
                        refuse("statement-image-unreadable", "the statement image holds something other than %s at a layer's root "
                               "(its name is not printed): a statement image holds those two files and nothing else; nothing was "
                               "tagged or sent" % " and ".join(STATEMENT_FILES))
                    f = tf.extractfile(m) if m.isreg() else None
                    members.append((name, m.isreg(), f.read() if f is not None else b""))
        except (tarfile.TarError, EOFError, OSError, zlib.error):
            refuse("statement-image-unreadable", "a layer of the statement image is not a tar: nothing was tagged or sent")
        for name, regular, data in members:
            if not regular:
                refuse("statement-image-unreadable", "%s in the statement image is no regular file: nothing was tagged or sent" % name)
            found[name].append(data)
    for name, got in found.items():
        if len(got) != 1:
            refuse("statement-image-unreadable", "the statement image holds %d files %s, not one: nothing was tagged or sent" % (len(got), name))
    if len(found["statement.sig"][0]) != SIGNATURE_BYTES:
        refuse("statement-image-unreadable", "the statement image's signature is not %d bytes: nothing was tagged or sent" % SIGNATURE_BYTES)
    return found["statement.json"][0], found["statement.sig"][0]


def cmd_push_statement(t: Twin, path: str, store_id: str, docker: str, approve: Optional[str]) -> int:
    """A release statement's image into sdv-twin/releases under the tag its own sequence gives (statement_tag()), printed and approved
    like a step. Refused before anything is printed when the state records that tag `pushed`, or records under it another
    statement, signature or store ID (statement-tag-used): a tag is used once and never moved. A push of the same statement,
    signature and image on record as `sending` or `unverified` (its docker push or its read-back failed) is taken up again:
    under the approval the registry's read decides. Then, under the approval: the tag read in the repository,
    refused when it stands there (statement-tag-taken), unless a push taken up again finds the store ID itself under it, which is
    recorded `pushed` with nothing sent; the image proved from its save stream: one platform's manifest, linux/<the statement's
    arch>, no Entrypoint and no Cmd (statement-image-runnable), and its layers holding the statement file's bytes and the
    statement.sig beside the file (statement-differs), and nothing else; and then as an app's push from the tag on, recorded with the
    statement's sha256 and the signature's."""
    n = t.n
    if not DIGEST.fullmatch(store_id):
        refuse("push-digest-invalid", "the store ID is sha256: and 64 lower-case hex digits")
    data, st = read_statement(path)
    sig = read_signature(path)
    if t.state.status("ota-repositories") != "created":
        refuse("push-needs-repository", "the step ota-repositories is not recorded as made and proven (TWIN_ECR=1, then apply "
               "ota-repositories): there is no sdv-twin/releases to push to")
    repo, tag, kind = RELEASES_REPOSITORY, statement_tag(st), statement_kind(st)
    key = "%s:%s" % (repo, tag)
    sha, sig_sha = hashlib.sha256(data).hexdigest(), hashlib.sha256(sig).hexdigest()
    record = (t.state.data.get("pushes") or {}).get(key)
    if key in (t.state.data.get("pushes") or {}):
        same = (isinstance(record, dict) and record.get("status") != "pushed" and record.get("store_id") == store_id
                and record.get("statement_sha256") == sha and record.get("signature_sha256") == sig_sha)
        if not same:
            refuse("statement-tag-used", "the state records %s as pushed already, or a push of another statement, signature or image "
                   "under it: a tag is used once and never moved. A newer statement takes a higher sequence, and a rollback is such a "
                   "statement naming the older image" % key)
    again = str(record["status"]) if isinstance(record, dict) else None
    try:
        prefix = shlex.split(docker)
    except ValueError:
        prefix = []
    if not prefix:
        refuse("push-docker-invalid", "--docker names no command")
    ref = "%s/%s:%s" % (n.registry, repo, tag)
    calls = [c_login_password(), c_image_by_tag(repo, tag)]
    rd = t.render(Step("push", "-", "a release statement into sdv-twin/releases", lambda t, r: Built(calls), None, kind="other"))
    facts = {"repository": repo, "tag": tag, "store_id": store_id, "statement_sha256": sha, "signature_sha256": sig_sha, "docker": prefix}
    digest = render_hash(t, rd, "push", calls, dict(facts, again=again) if again else facts)
    if not approved(t, "push", "push", digest, approve):
        say("push: %s:%s, the statement image by its store ID; the statement in it is proved against the file first"
            % (repo, tag))
        for what, value in (("repository", repo), ("tag", tag), ("kind", kind), ("sequence", str(st["sequence"])), ("app", st["app"]),
                            ("image_id", st["image_id"]), ("statement sha256", sha), ("signature sha256", sig_sha), ("store ID", store_id),
                            ("docker", shlex.join(prefix))):
            say("  %s: %s" % (what, value))
        if again:
            say("  on record: a push of this statement and image that ended `%s`; the registry's read decides: the tag absent, it is "
                "sent again; the store ID under it, it is recorded as pushed and nothing is sent; another image, it is refused" % again)
        say("%d call(s) of the CLI (the password goes by a pipe into docker's stdin; docker's save, inspect, tag, login, push and rmi "
            "are not the CLI's):" % len(calls))
        show_calls(calls)
        say("render sha256: %s" % digest)
        say("to go on, once the owner said yes to this push: twinctl push --statement %s --store-id %s --docker %s --approve push:%s"
            % (shlex.quote(path), store_id, shlex.quote(docker), digest))
        note_approval(t, "push", "push", digest, "shown")
        return EXIT_SHOWN
    require_operator(t)
    note_approval(t, "push", "push", digest, "used")
    got = t.aws.read(c_image_by_tag(repo, tag), "push")
    details = [d for d in (got or {}).get("imageDetails", []) or [] if isinstance(d, dict)]
    if again and len(details) == 1 and details[0].get("imageDigest") == store_id:
        # the push on record put the image after all (its read-back failed, or docker push ended in an error after the upload): the
        # tag stands with this very image, so it is recorded, and nothing is sent
        assert isinstance(record, dict)
        note_statement(t, key, st, sha)
        record.update(manifest_digest=store_id, status="pushed", at=now())
        t.state.save()
        say("push: %s:%s: the store ID stands under the tag already (the push on record as `%s` put it); recorded as pushed, nothing "
            "sent." % (repo, tag, again))
        return EXIT_OK
    if details:
        refuse("statement-tag-taken", "the repository holds the tag %s already: a tag is used once and never moved (the repository is "
               "IMMUTABLE). Nothing was tagged or sent, and the approval is not spent" % tag)
    blobs: Dict[str, bytes] = {}
    proved, config = proved_config(prefix, store_id, blobs)
    if config.get("architecture") != st["arch"] or config.get("os") != "linux":
        refuse("image-not-the-arch", "the statement image is not linux/%s: nothing was tagged or sent" % st["arch"])
    inner = config.get("config")
    if isinstance(inner, dict) and (inner.get("Entrypoint") or inner.get("Cmd")):
        refuse("statement-image-runnable", "the statement image's config names an Entrypoint or a Cmd: a statement travels as an image "
               "that runs nothing (built FROM scratch with its two files); nothing was tagged or sent")
    held, held_sig = statement_in_save(blobs, store_id)
    if held != data:
        refuse("statement-differs", "the statement in the image is not the statement file's bytes: nothing was tagged or sent")
    if held_sig != sig:
        refuse("statement-differs", "the signature in the image is not the %s beside the statement file (another statement's, or "
               "another signing): nothing was tagged or sent" % SIGNATURE_FILE)
    if not other_names(prefix, store_id, ref):
        refuse("push-image-unnamed", "the image the store ID names has no name of its own (docker image inspect gives it none but the "
               "registry's reference): the tag is removed after the push by `docker rmi`, which would remove the image with it. Give it "
               "a name first (docker tag <store ID> <a local name>); nothing was tagged or sent")
    note_statement(t, key, st, sha)
    return pushed_by_tag(t, prefix, store_id, repo, tag, ref, digest, {"config_digest": proved, "statement_sha256": sha,
                                                                         "signature_sha256": sig_sha})


def note_statement(t: Twin, key: str, st: Dict[str, Any], sha: str) -> None:
    """The statement's image_id, kind, sequence and sha256 in the state's `statements`, under its push's key, beside the push's
    record (which keeps its own fields): what `select` reads. Written once the image is proved, before the tag; select
    takes it only beside a push record `pushed` of the same statement sha256."""
    t.state.data.setdefault("statements", {})[key] = {"image_id": st["image_id"], "kind": statement_kind(st), "sequence": st["sequence"],
                                                      "statement_sha256": sha}
    t.state.save()


# --- ecr-config (the image transport): the pulling host's one root-only file

CREDENTIAL_HOST = re.compile(r"[A-Za-z0-9-]{1,63}\.credentials\.iot\.[a-z0-9-]{1,32}\.amazonaws\.com")


def write_private(path: Path, data: bytes) -> None:
    """`data` into `path` by write-then-rename, the file made with mode 0600 (on Windows a mode is only the read-only flag: the file is
    copied to the pulling host, which keeps it root-only)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.chmod(str(tmp), 0o600)
    os.replace(str(tmp), str(path))


_DECIMAL = re.compile(r"-?[0-9]+(\.[0-9]+)?")
_CODE = re.compile(r"0x[0-9a-fA-F]+|[0-9]+")


def cockpit_desired_payload(key: str, value: Optional[str], clear: bool) -> Dict[str, Any]:
    """The `config` shadow's update for one cockpit key, {"state": {"desired": {KEY: value or null}}}, or a refusal by
    its name, before anything is printed: a key not in the cockpit table, one of config's own, a report-only key, a value
    not of the key's kind. An enum takes a decimal or 0x code of its configArray, a bool `true` or `false`, a temperature a
    decimal on the grid: nothing is rounded. No value is printed in a refusal."""
    if key in CONFIG_REPORTED_KEYS[:4]:
        refuse("cockpit-key-is-config", "the key is one of config's own (rate_hz, paths, image_id, scenario): cockpit-desired never "
               "writes them; nothing was printed or sent")
    entry = {e.key: e for e in COCKPIT.ENTRIES}.get(key)
    if entry is None:
        refuse("cockpit-key-unknown", "the key is not one of the cockpit table's twelve (sdv/aaos/cockpit_table.py): nothing was "
               "printed or sent")
    if not entry.settable:
        refuse("cockpit-not-settable", "the key is report only in the cockpit table (the speed display units, a rear area): nothing "
               "was printed or sent")
    if clear:
        return {"state": {"desired": {key: None}}}
    text = value or ""
    got: Any = None
    if entry.kind == "enum" and _CODE.fullmatch(text):
        got = int(text, 16) if text.startswith("0x") else int(text, 10)
    elif entry.kind == "bool" and text in ("true", "false"):
        got = text == "true"
    elif entry.kind == "temp" and _DECIMAL.fullmatch(text):
        exact = decimal.Decimal(text) * 10
        lo, hi, step = COCKPIT.TEMP_GRID
        if exact == exact.to_integral_value() and lo <= exact <= hi and (int(exact) - lo) % step == 0:
            got = int(exact) / 10.0
    if got is None or not COCKPIT.allowed_value(entry, got):
        refuse("cockpit-value-refused", "the value is not one the cockpit table lets the key hold (an enum: a decimal or 0x code of its "
               "configArray; a bool: true or false; a temperature: a decimal on the grid, never rounded): nothing was printed or sent")
    return {"state": {"desired": {key: got}}}


def shadow_files(t: Twin, kind: str, thing: str, text: str) -> Tuple[Path, Path]:
    """The body and reply files of one write into a thing's shadow, named by the thing and the payload: salted and hashed, as
    the render's hash is, so the name says nothing of the thing's. Two runs for two cars or with two payloads never share a
    file; two with the same of both write the same bytes. The printing run and the approved run get the same names."""
    tag = hashlib.sha256(salt(t.top) + (thing + "\n" + text).encode("utf-8")).hexdigest()[:16]
    replies = t.state_dir / "replies"
    return replies / ("%s-%s.json" % (kind, tag)), replies / ("%s-reply-%s.json" % (kind, tag))


def send_desired(t: Twin, kind: str, call: Call, reply: Path, payload: Dict[str, Any], record: Dict[str, Any]) -> str:
    """The one write of cockpit-desired or select, its record already `sending`. The record turns `written` only when the
    service's reply (the accepted update: the request's own state) holds the approved desired state; the reply's text is
    returned. A write the service refused is `failed`, one whose reply holds anything else, or cannot be read, `unverified`."""
    with contextlib.suppress(OSError):
        reply.unlink()                                  # an earlier run's reply of the same name is never the one judged
    got = t.aws.run(call)
    if got.rc != 0:
        record["status"] = "failed"
        t.state.save()
        refuse(kind + "-failed", "the shadow's update ended in the service's error %s: the state records it failed" % got.code)
    want = payload["state"]["desired"]
    try:
        answer = reply.read_text(encoding="utf-8")
        state = json.loads(answer)["state"]
        held = state.get("desired")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        answer, held = "", False
    if all(value is None for value in want.values()):
        # a clear: the service's documentation does not say whether its reply holds the null or leaves the key out
        if held is None and answer:
            held = {}
        if isinstance(held, dict):
            held = dict(want, **held)
    if held != want:
        record["status"] = "unverified"
        t.state.save()
        refuse(kind + "-unverified", "the service took a write, but its reply does not hold the approved desired state: what the "
               "thing's %s shadow now holds is not known; the state records it unverified. Read the shadow before any other write"
               % _option(call, "--shadow-name"))
    record["status"] = "written"
    t.state.save()
    return answer


def cmd_cockpit_desired(t: Twin, key: str, value: Optional[str], clear: bool, car: Optional[int], approve: Optional[str]) -> int:
    """One cockpit key into the desired state of the orders' shadow (orders_shadow()) of the twin's thing or fleet car `car`'s, printed and
    approved like a push; recorded in the state before it is sent; the reply printed through the redactor."""
    payload = cockpit_desired_payload(key, value, clear)
    if car is not None and car not in t.n.fleet:
        refuse("cockpit-car-unknown", "the names file gives no thing for that car (TWIN_FLEET_THING_%d): nothing was printed or sent" % car)
    made = "thing" if car is None else "fleet-thing-%d" % car
    if t.state.status(made) != "created":
        refuse("cockpit-needs-thing", "the step %s is not recorded as made and proven: there is no thing to write a shadow "
               "of; nothing was printed or sent" % made)
    thing = t.n.thing if car is None else t.n.fleet_thing(car)
    shadow = orders_shadow(t, car)
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    body, reply = shadow_files(t, COCKPIT_STEP, thing, text)
    call = W("iot-data", "update-thing-shadow", "--thing-name", thing, "--shadow-name", shadow, "--cli-binary-format", "raw-in-base64-out",
             "--payload", "file://" + body.as_posix(), reply.as_posix())
    rd = t.render(Step(COCKPIT_STEP, "-", "one cockpit key into %s's desired state" % shadow, lambda t, r: Built([call]), None, kind="other"))
    digest = render_hash(t, rd, COCKPIT_STEP, [call], {"payload": payload, "car": car})
    if not approved(t, COCKPIT_STEP, COCKPIT_STEP, digest, approve):
        say("cockpit-desired: one cockpit key into the %s shadow's desired state of %s"
            % (shadow, "the twin's thing" if car is None else "fleet car %d's thing" % car))
        say("  thing: %s" % thing)
        if shadow == "config":
            say("  a first write makes the thing's `config` named shadow when it is not there yet; the teardown of the step %s "
                "deletes it" % ("shadows" if car is None else "fleet-shadows-%d" % car))
        else:
            say("  it is the orders' shadow, which the device may only read: the car takes it once its connector runs with "
                "SDV_TWIN_ORDERS=wish")
        say("  payload:")
        say(text, as_json=True)
        say("1 call of the CLI (the payload's file is written at the approval):")
        show_calls([call])
        say("render sha256: %s" % digest)
        say("to go on, once the owner said yes to this write: twinctl cockpit-desired --key %s %s%s --approve %s:%s"
            % (key, "--clear" if clear else "--value " + shlex.quote(value or ""), "" if car is None else " --car %d" % car, COCKPIT_STEP, digest))
        note_approval(t, COCKPIT_STEP, COCKPIT_STEP, digest, "shown")
        return EXIT_SHOWN
    require_operator(t)
    note_approval(t, COCKPIT_STEP, COCKPIT_STEP, digest, "used")
    spend(t, COCKPIT_STEP, COCKPIT_STEP, digest)
    write_atomic(body, (text + "\n").encode("ascii"))
    record = {"key": key, "value": payload["state"]["desired"][key], "car": car, "status": "sending", "at": now()}
    t.state.data.setdefault("cockpit_desired", []).append(record)
    t.state.save()
    answer = send_desired(t, COCKPIT_STEP, call, reply, payload, record)
    say("cockpit-desired: written; the service's reply:")
    say(answer, as_json=True)
    return EXIT_OK


# --- select: the one image_id a car installs, into the config shadow's desired state

def select_id(image_id: str) -> None:
    """The ID's form, before anything is read or printed: sha256: and 64 lower-case hex digits (select-id-form). No value is printed."""
    if not DIGEST.fullmatch(image_id):
        refuse("select-id-form", "the image ID is not sha256: and 64 lower-case hex digits: nothing was printed or sent")


def statements_naming(t: Twin, image_id: str) -> List[Tuple[str, Dict[str, Any]]]:
    """The statement pushes that name `image_id`: (key, note) for each push into sdv-twin/releases the state records `pushed` whose
    `statements` note (note_statement()) holds that image_id and the push record's own statement sha256. A push `sending` or
    `unverified`, one recorded without its note, and the statement image's own digests (its config digest, its store ID) never
    match: only the statement's image_id does."""
    pushes = t.state.data.get("pushes") or {}
    notes = t.state.data.get("statements") or {}
    out = []
    for key in sorted(pushes):
        push, note = pushes[key], notes.get(key)
        if not key.startswith(RELEASES_REPOSITORY + ":") or not isinstance(push, dict) or not isinstance(note, dict):
            continue
        if (push.get("status") == "pushed" and note.get("image_id") == image_id and isinstance(note.get("statement_sha256"), str)
                and note.get("statement_sha256") == push.get("statement_sha256")):
            out.append((key, note))
    return out


def newer_statements(t: Twin, image_id: str, named: List[Tuple[str, Dict[str, Any]]]) -> List[str]:
    """For each kind of the statements naming `image_id`, the line saying a pushed statement of that kind with a higher sequence
    names another image (statements_naming()'s rule, so a push not `pushed` never counts): ota-lite looks statements up from
    their kind's spent sequence + 1 on, never back, so a board past this statement's sequence takes the image only by a newer statement naming it."""
    notes = t.state.data.get("statements") or {}
    others = sorted({n["image_id"] for n in notes.values() if isinstance(n, dict) and isinstance(n.get("image_id"), str)
                     and n["image_id"] != image_id})
    lines = []
    for kind in sorted({str(note.get("kind")) for _key, note in named}):
        mine = [note["sequence"] for _key, note in named if str(note.get("kind")) == kind and type(note.get("sequence")) is int]
        newer = [note["sequence"] for other in others for _key, note in statements_naming(t, other)
                 if str(note.get("kind")) == kind and type(note.get("sequence")) is int and mine and note["sequence"] > max(mine)]
        if newer:
            lines.append("  a newer %s statement is on record (sequence %d) naming another image: a board past sequence %d takes this "
                         "image only by a newer statement naming it" % (kind, max(newer), max(mine)))
    return lines


def cmd_select(t: Twin, image_id: str, car: Optional[int], approve: Optional[str]) -> int:
    """The orders' shadow's (orders_shadow()) desired image_id of the twin's thing or fleet car `car`'s, cockpit-desired's form: refused unless a
    pushed statement names the ID (by the state's record of the push, not the registry); printed and approved like a push; the
    breaker read as armed under the approval; recorded in the state before it is sent; the reply printed through the redactor."""
    select_id(image_id)
    if car is not None and car not in t.n.fleet:
        refuse("select-car-unknown", "the names file gives no thing for that car (TWIN_FLEET_THING_%d): nothing was printed or sent" % car)
    made = "thing" if car is None else "fleet-thing-%d" % car
    if t.state.status(made) != "created":
        refuse("select-needs-thing", "the step %s is not recorded as made and proven: there is no thing to write the config shadow of; "
               "nothing was printed or sent" % made)
    named = statements_naming(t, image_id)
    if not named:
        refuse("select-unsigned", "no statement push the state records `pushed` in %s names that image ID (a push on record as sending or "
               "unverified, or recorded without its note, names none): the board would refuse it at the statement. Sign a statement for it, "
               "build its image (sign_release.py image) and push it (twinctl push --statement) first; nothing was printed or sent"
               % RELEASES_REPOSITORY)
    payload = {"state": {"desired": {"image_id": image_id}}}
    thing = t.n.thing if car is None else t.n.fleet_thing(car)
    shadow = orders_shadow(t, car)
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    body, reply = shadow_files(t, SELECT_STEP, thing, text)
    call = W("iot-data", "update-thing-shadow", "--thing-name", thing, "--shadow-name", shadow, "--cli-binary-format", "raw-in-base64-out",
             "--payload", "file://" + body.as_posix(), reply.as_posix())
    rd = t.render(Step(SELECT_STEP, "-", "the image_id a car installs into %s's desired state" % shadow, lambda t, r: Built([call]), None,
                       kind="other"))
    digest = render_hash(t, rd, SELECT_STEP, [call], {"payload": payload, "car": car, "statements": [dict(note, key=key) for key, note in named]})
    if not approved(t, SELECT_STEP, SELECT_STEP, digest, approve):
        say("select: the image_id the %s shadow's desired state names, of %s"
            % (shadow, "the twin's thing" if car is None else "fleet car %d's thing" % car))
        say("  thing: %s" % thing)
        say("  image_id: %s" % image_id)
        for key, note in named:
            say("  statement: %s (%s, sequence %s)" % (key, note.get("kind"), note.get("sequence")))
        for line in newer_statements(t, image_id, named):
            say(line)
        if shadow == "config":
            say("  a first write makes the thing's `config` named shadow when it is not there yet; the teardown of the step %s "
                "deletes it" % ("shadows" if car is None else "fleet-shadows-%d" % car))
        else:
            say("  it is the orders' shadow, which the device may only read: the car takes it once its connector runs with "
                "SDV_TWIN_ORDERS=wish")
        say("  payload:")
        say(text, as_json=True)
        say("1 call of the CLI (the payload's file is written at the approval):")
        show_calls([call])
        say("render sha256: %s" % digest)
        say("to go on, once the owner said yes to this write: twinctl select --image-id %s%s --approve %s:%s"
            % (image_id, "" if car is None else " --car %d" % car, SELECT_STEP, digest))
        note_approval(t, SELECT_STEP, SELECT_STEP, digest, "shown")
        return EXIT_SHOWN
    require_operator(t)
    note_approval(t, SELECT_STEP, SELECT_STEP, digest, "used")
    passed: Dict[str, str] = {}
    block = alarms_block(t, by_data=True, passed=passed)
    if block:
        refuse("select-breaker-not-armed", block + ": nothing was written, and the approval is not spent")
    note_passed(t, SELECT_STEP, passed)
    spend(t, SELECT_STEP, SELECT_STEP, digest)
    write_atomic(body, (text + "\n").encode("ascii"))
    record = {"image_id": image_id, "car": car, "status": "sending", "at": now()}
    t.state.data.setdefault("select", []).append(record)
    t.state.save()
    answer = send_desired(t, SELECT_STEP, call, reply, payload, record)
    say("select: written; the service's reply:")
    say(answer, as_json=True)
    return EXIT_OK


def cmd_ecr_config(t: Twin, out_value: str) -> int:
    """The pulling host's file for sdv/cloud/ecrlogin.py and the updater's --registry-file: the credential endpoint, the role alias,
    the region and the registry host, as JSON, outside every work tree, mode 0600. Nothing of its content is printed: the endpoint's
    prefix and the registry's account are identifiers (the account id stands in this one file per pulling host)."""
    n = t.n
    out = Path(os.path.abspath(os.path.expanduser(out_value)))
    why = REDACT.in_a_work_tree(out)
    if why:
        refuse("inside-a-work-tree", "the pulling host's file would lie %s: it stays outside every work tree (nothing was read or written)" % why)
    if t.state.status("role-alias") != "created":
        refuse("ecr-config-needs-role-alias", "the step role-alias is not recorded as made and proven (TWIN_PULL_ROLE, then apply role-alias): "
               "the file would name an alias that nothing stands behind; nothing was read or written")
    require_caller(t)
    host = str((t.aws.read(c_credential_endpoint(), "ecr-config") or {}).get("endpointAddress", ""))
    if not CREDENTIAL_HOST.fullmatch(host):
        refuse("endpoint-unreadable", "the reply names no host of the credential provider's form (<prefix>.credentials.iot.<region>."
               "amazonaws.com); the value is not printed; nothing was written")
    doc = {"credential_endpoint": host, "role_alias": ROLE_ALIAS, "region": n.region, "registry": n.registry}
    write_private(out, (json.dumps(doc, indent=1) + "\n").encode("ascii"))
    say("ecr-config: the pulling host's file is written, mode 0600, at %s; its content is not printed (the credential endpoint, the role "
        "alias, the region and the registry host, which holds the account): copy it to the host, root-only." % out)
    return EXIT_OK


# --- branch-scan: the one command that runs git

def _git(repo: Path, *args: str) -> bytes:
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")}
    try:
        done = subprocess.run(["git", "-C", str(repo), "-c", "core.quotepath=off"] + list(args), stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, env=env, timeout=1800)
    except (OSError, subprocess.TimeoutExpired) as e:
        refuse("git-failed", "git could not be run (%s); a linked work tree made on Windows does not open in WSL" % type(e).__name__)
    if done.returncode != 0:
        refuse("git-failed", "git %s failed (exit %d)" % (args[0], done.returncode))
    return done.stdout


def cmd_branch_scan(state_dir: Path, repo: Path, base: str, rev: str, record: Optional[str]) -> int:
    """Each literal of the state: in the files git tracks or does not ignore; in the patches of base..rev; in their
    commit messages; and in the record commit, when one is named. Prints kinds, positions and counts, never a value."""
    for name in (base, rev, record or "HEAD"):
        if not re.fullmatch(r"[A-Za-z0-9._/~^-]{1,200}", name) or name.startswith("-"):
            refuse("revision-invalid", "a revision is not a name git takes here")
    REDACT.load_literals(state_dir)
    kinds = json.loads((state_dir / REDACT.LITERALS_FILE).read_text(encoding="utf-8"))["literals"]
    OUT.use(kinds)
    needles = [(kind, i, value.encode("utf-8")) for kind in sorted(kinds) for i, value in enumerate(kinds[kind], 1)]
    hits: Dict[Tuple[str, int, str], Set[str]] = {}

    def look(where: str, what: str, data: bytes) -> None:
        for kind, i, needle in needles:
            if needle in data:
                hits.setdefault((kind, i, where), set()).add(what)

    files = [f for f in _git(repo, "ls-files", "-z", "--cached", "--others", "--exclude-standard").decode("utf-8", "replace").split("\0") if f]
    for rel in files:
        try:
            look("files", rel, (repo / rel).read_bytes())
        except OSError:
            continue
        look("file names", rel, rel.encode("utf-8"))
    commits = [c for c in _git(repo, "rev-list", "%s..%s" % (base, rev)).decode("ascii", "replace").split() if c]
    if record:
        commits += [c for c in _git(repo, "rev-list", "-1", record).decode("ascii", "replace").split() if c and c not in commits]
    for commit in commits:
        look("commit messages", commit[:12], _git(repo, "show", "-s", "--format=%B%n%an%n%ae%n%cn%n%ce", commit))
        look("history", commit[:12], _git(repo, "show", "--format=", "--no-color", "--no-ext-diff", "--no-textconv", "-m", "--text", commit))
    say("branch-scan: %d literal(s) of %d kind(s); %d file(s); %d commit(s) of %s..%s%s"
        % (len(needles), len(kinds), len(files), len(commits), base, rev, " and the record commit" if record else ""))
    for (kind, i, where), what in sorted(hits.items()):
        say("  FOUND value %d of the kind %s in %s: %d (%s)" % (i, kind, where, len(what), ", ".join(sorted(what)[:8])), err=True)
    if hits:
        say("branch-scan: NOT clean. A literal that one commit added and the next removed is still in the history.", err=True)
        return EXIT_REFUSED
    say("branch-scan: clean (the files, the history's patches, the commit messages).")
    return EXIT_OK


# --- exit-checks

def _monitor_prefix() -> str:
    """The excluded branch's prefix, from the stack's own module: it is spelled in no file of this directory."""
    return str(_by_file("_sdv_stack_attribution", REPO / "sdv" / "stack" / "attribution.py").MONITOR_PREFIX)


def _allowlist() -> Tuple[Set[str], Set[str]]:
    doc = json.loads((REPO / "sdv" / "connector" / "twin_allowlist.json").read_text(encoding="utf-8"))
    paths = {str(e["path"]) for e in doc["entries"]}
    return paths, {str(e["path"]) for e in doc["entries"] if "S" in e.get("channels", [])}


def exit_checks(t: Twin, min_vss_keys: int, athena_paths: Optional[Path]) -> List[Tuple[str, str, Dict[str, Any]]]:
    """The checks' table: (check, pass | FAIL | not-run, the result as counts and shapes). Read-only."""
    n, aws = t.n, t.aws
    out: List[Tuple[str, str, Dict[str, Any]]] = []

    def add(name: str, ok: Optional[bool], **shape: Any) -> None:
        out.append((name, "not-run" if ok is None else ("pass" if ok else "FAIL"), shape))

    block = _policy_of(aws.read(c_account_block(t)), "PublicAccessBlockConfiguration") or {}
    shape = {"true": sum(1 for v in block.values() if v is True)}
    # The check passes only on the twin's own region. The second read is there so that a late region is not taken for
    # a setting that is absent. The twin's region is never GLOBAL_REGION (names-region-not-taken), so the second read
    # is always another read. This is a read strategy, not a consistency or propagation-time guarantee.
    east = _policy_of(aws.read(c_account_block(t, GLOBAL_REGION)), "PublicAccessBlockConfiguration") or {}
    shape["true_read_through_us_east_1"] = sum(1 for v in east.values() if v is True)
    add("account-level Block Public Access", len(block) == 4 and all(v is True for v in block.values()), **shape)
    status = aws.read(R("s3api", "get-bucket-policy-status", "--bucket", n.bucket))
    add("the bucket's policy status", _policy_of(status, "PolicyStatus", "IsPublic") is False, read=status is not None)
    groups = (aws.read(C_SECURITY_GROUPS) or {}).get("SecurityGroups", []) or []
    world, cidr_rules, ssh32 = 0, 0, 0
    for g in groups:
        for p in g.get("IpPermissions", []) or []:
            ranges = [str(x.get("CidrIp")) for x in p.get("IpRanges", []) or []] + [str(x.get("CidrIpv6")) for x in p.get("Ipv6Ranges", []) or []]
            for c in ranges:
                cidr_rules += 1
                world += 1 if c in ("0.0.0.0/0", "::/0") else 0
                ssh32 += 1 if (c.endswith("/32") and p.get("IpProtocol") == "tcp" and p.get("FromPort") == 22 and p.get("ToPort") == 22) else 0
    add("security groups", world == 0 and cidr_rules == 1 and ssh32 == 1, groups=len(groups), cidr_rules=cidr_rules, open_to_the_world=world,
        tcp_22_from_one_address=ssh32)
    authorizers = (aws.read(C_AUTHORIZERS) or {}).get("authorizers", []) or []
    add("IoT authorizers", not authorizers, count=len(authorizers))
    domains = (aws.read(C_DOMAINS) or {}).get("domainConfigurations", []) or []
    # The default endpoints have configurations of their own: the listing holds iot:Data-ATS and
    # iot:CredentialProvider in an account with no custom domain. A name with a colon is one no customer can make:
    # CreateDomainConfiguration takes [\w.-]+, while a listing's names are [\w.:-]+ (the API reference). So a custom
    # domain is a listed configuration whose name has no colon; an entry without a name of its own counts as one.
    custom = [d for d in domains if not (isinstance(d, dict) and isinstance(d.get("domainConfigurationName"), str)
                                         and ":" in d["domainConfigurationName"])]
    add("IoT domain configurations", not custom, listed=len(domains), custom=len(custom))
    pools = (aws.read(C_POOLS) or {}).get("IdentityPools", []) or []
    add("Cognito identity pools", not pools, count=len(pools))
    fp = t.render(t.step("function-policy"), strict=False)
    present, diffs = observe(t, fp)
    urls = (aws.read(R("lambda", "list-function-url-configs", "--function-name", n.function)) or {}).get("FunctionUrlConfigs", []) or []
    add("the function: no URL, one statement per breaker alarm", present and not diffs and not urls, urls=len(urls), policy_as_rendered=present
        and not diffs)
    rule = _policy_of(aws.read(R("iot", "get-topic-rule", "--rule-name", n.rule)), "rule") or {}
    actions = rule.get("actions", []) or []
    add("the rule's actions", len(actions) == 1 and list(actions[0]) == ["firehose"] and not rule.get("errorAction"), actions=len(actions),
        kinds=sorted({k for a in actions for k in a}), **({"error_action": True} if rule.get("errorAction") else {}))
    roles_ok, roles = True, 0
    for step in t.steps:
        if step.kind != "owner" or not step.id.endswith("-role"):  # the owner-made roles: an adopted log group has no trust policy
            continue
        roles += 1
        rd = t.render(step, strict=False)
        got = aws.read(rd.built.reads[0][1])
        roles_ok = roles_ok and canon_policy(_policy_of(got, "Role", "AssumeRolePolicyDocument")) == canon_policy(rd.render.obj(step.id + "-trust"))
    topic_ok: Optional[bool] = None
    if n.notice:
        present, diffs = observe(t, t.render(t.step("notice-topic"), strict=False))
        topic_ok = present and not diffs
    rest = (aws.read(C_REST_APIS) or {}).get("items", []) or []
    http = (aws.read(C_HTTP_APIS) or {}).get("Items", []) or []
    add("the topic's policy, the roles' trust policies, no API", roles_ok and topic_ok is not False and not rest and not http,
        roles_read=roles, trusts_as_rendered=roles_ok, topic_policy_as_rendered=topic_ok, apis=len(rest) + len(http))
    top = aws.read(c_objects(t, top=True)) or {}
    prefixes = sorted(str(p.get("Prefix")) for p in top.get("CommonPrefixes", []) or [])
    loose = len(top.get("Contents", []) or [])
    add("the bucket's top-level prefixes", set(prefixes) <= {"telemetry/", "errors/", "athena-results/"} and not loose, prefixes=prefixes,
        objects_outside_a_prefix=loose)
    # S11: first the reads are not empty, then every key is on the allowlist and none lies under the excluded branch
    paths, shadow_paths = _allowlist()
    excluded = _monitor_prefix()
    keys: Dict[str, List[str]] = {}
    others, drive = 0, "not reported"
    for shadow in SHADOWS:
        call = c_shadow_read(t, shadow)
        outfile = Path(call.args[-1])
        if outfile.exists():
            outfile.unlink()
        got = aws.read(call)
        try:
            reported = json.loads(outfile.read_text(encoding="utf-8"))["state"]["reported"] if got is not None else {}
        except (OSError, ValueError, KeyError, TypeError):
            reported = {}
        keys[shadow] = sorted(str(k) for k in reported) if shadow == "vss" else sorted(str(p) for p in reported.get("paths", []) or [])
        if shadow == "config":
            others = config_outside(reported, n.wish)
            said = reported.get("consent")
            word = said.get("drive") if isinstance(said, dict) else None
            drive = word if word in CONSENT_WORDS else drive          # a car without this consent has no vss key, and that is no fault of a link
    everything = keys["vss"] + keys["config"]
    under = sum(1 for k in everything if k.startswith(excluded))
    s11 = (len(keys["vss"]) >= max(1, min_vss_keys) and set(keys["vss"]) <= shadow_paths and set(keys["config"]) <= paths
           and not under and not others)
    add("S11: the shadows' keys", s11, vss_keys=len(keys["vss"]), config_paths=len(keys["config"]), least_expected=max(1, min_vss_keys),
        outside_the_allowlist=len(set(keys["vss"]) - shadow_paths) + len(set(keys["config"]) - paths),
        under_the_excluded_branch=under, config_keys_outside_the_cockpit=others, consent_to_the_drive_data=drive)
    # the same row for each car whose fleet-thing-k is on record (a car that left the set keeps its
    # shadows until their teardown). Its "at least one vss key" part applies once a run of its fleet-active-k is on record since its
    # thing was made; before that, a car with no shadow is no failure, and its allowlist part passes (nothing is there)
    for k in FLEET_CARS:
        if t.state.status("fleet-thing-%d" % k) not in OURS:
            continue
        if k not in n.fleet:
            add("S11: the shadows' keys of fleet car %d" % k, None, why="TWIN_FLEET_THING_%d is not given" % k)
            continue
        car: Dict[str, List[str]] = {}
        found, car_others = 0, 0
        for shadow in SHADOWS:
            call = c_shadow_read(t, shadow, k)
            outfile = Path(call.args[-1])
            if outfile.exists():
                outfile.unlink()
            got = aws.read(call)
            found += 1 if got is not None else 0
            try:
                reported = json.loads(outfile.read_text(encoding="utf-8"))["state"]["reported"] if got is not None else {}
            except (OSError, ValueError, KeyError, TypeError):
                reported = {}
            car[shadow] = sorted(str(x) for x in reported) if shadow == "vss" else sorted(str(p) for p in reported.get("paths", []) or [])
            if shadow == "config":
                car_others = config_outside(reported, n.wish)
        entries = t.state.data["steps"]
        made = entries.get("fleet-thing-%d" % k, {}).get("made")
        ran = (t.state.status("fleet-active-%d" % k) in ("done", STALE) and isinstance(made, str)
               and entries.get("fleet-active-%d" % k, {}).get("ran_on") == made)
        everything = car["vss"] + car["config"]
        under = sum(1 for x in everything if x.startswith(excluded))
        ok = (set(car["vss"]) <= shadow_paths and set(car["config"]) <= paths and not under and not car_others
              and (len(car["vss"]) >= max(1, min_vss_keys) or not ran))
        add("S11: the shadows' keys of fleet car %d" % k, ok, named_shadows=found, vss_keys=len(car["vss"]), config_paths=len(car["config"]),
            least_expected=max(1, min_vss_keys) if ran else 0,
            outside_the_allowlist=len(set(car["vss"]) - shadow_paths) + len(set(car["config"]) - paths), under_the_excluded_branch=under,
            config_keys_outside_the_cockpit=car_others)
    for k in ([0] + [j for j in t.fleet_cars if j in n.fleet]) if n.wish else []:
        if t.state.status(wish_steps(k)[1]) not in OURS:
            continue
        doc = shadow_state(t, WISH_SHADOW, k)
        desired = doc.get("desired")
        stray = [x for x in desired if x not in CONFIG_DESIRED_KEYS and x not in COCKPIT_SETTABLE] if isinstance(desired, dict) else []
        add("the orders' shadow%s: the operator's keys, and nothing reported into it" % (" of fleet car %d" % k if k else ""),
            isinstance(desired, dict) and not stray and not doc.get("reported"), read=bool(doc), other_keys=len(stray),
            reported=bool(doc.get("reported")))
        doc = shadow_state(t, "config", k)
        old, says = doc.get("desired"), changed_over(doc.get("reported"))
        add("the orders%s are read from `wish`, and none is left in `config`" % (" of fleet car %d" % k if k else ""), says and not old,
            read=bool(doc), changed_over=says, orders_left_in_config=len(old) if isinstance(old, dict) else int(bool(old)))
    if athena_paths is None:
        add("S11: Athena's distinct paths", None, why="the session's query result was not given (--athena-paths)")
    else:
        try:
            distinct = [str(x) for x in json.loads(athena_paths.read_text(encoding="utf-8"))]
        except (OSError, ValueError, TypeError):
            distinct = []
        add("S11: Athena's distinct paths", bool(distinct) and set(distinct) <= paths and not [p for p in distinct if p.startswith(excluded)],
            paths=len(distinct), outside_the_allowlist=len(set(distinct) - paths),
            under_the_excluded_branch=sum(1 for p in distinct if p.startswith(excluded)))
    if n.ecr:
        out += ecr_exit_checks(t)
    if n.pull_role:
        out += pull_exit_checks(t)
    return out


CONSENT_WORDS = ("given", "withdrawn", "never asked", "not readable")          # sdv/connector/consent.py's STATES (a test holds them equal)


def changed_over(reported: Any) -> bool:
    """Whether `config` reported says that the car's connector takes its orders from `wish`. The car's own word."""
    return isinstance(reported, dict) and reported.get(ORDERS_KEY) == ORDERS_WISH


def shadow_state(t: Twin, shadow: str, car: int = 0) -> Dict[str, Any]:
    """A named shadow's `state` as the service gives it now, or {} when it is not there or cannot be read."""
    state = shadow_doc(t, shadow, car).get("state")
    return state if isinstance(state, dict) else {}


def shadow_doc(t: Twin, shadow: str, car: int = 0) -> Dict[str, Any]:
    """A named shadow's whole document, or {} when it is not there or cannot be read."""
    call = c_shadow_read(t, shadow, car)
    outfile = Path(call.args[-1])
    if outfile.exists():
        outfile.unlink()
    if t.aws.read(call) is None:
        return {}
    try:
        doc = json.loads(outfile.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def config_outside(reported: Any, wish: bool = False) -> int:
    """The rule on the reported keys, the cockpit's part: how many keys of `config` reported are neither config's own (the rate, the paths, the status
    record's three, the Pi 5's two) nor one of the twelve cockpit keys or cockpit_link. `cockpit_last`, the connector's clear, is
    admitted as an object (an empty one too) of settable keys, each one of the six reasons; each other entry counts one,
    and a cockpit_last that is no object counts one. With `wish` (TWIN_WISH=1) `cockpit_decided` likewise: settable keys, each a
    DECIDED_MARK; and `orders`, its one word. `consent` is what the user said of each purpose, `security`
    the last security event of each cause (twin_view.py shows it). A count, never a key."""
    if not isinstance(reported, dict):
        return 0
    allowed = set(CONFIG_REPORTED_KEYS) | set(CONFIG_PI5_KEYS) | set(COCKPIT_KEYS) | {COCKPIT_LINK, "consent"} | {"security"}
    out = sum(1 for k in reported if str(k) not in allowed and k != COCKPIT_LAST and not (wish and k in (COCKPIT_DECIDED, ORDERS_KEY)))
    if wish and ORDERS_KEY in reported:
        out += reported[ORDERS_KEY] != ORDERS_WISH
    if wish and COCKPIT_DECIDED in reported:
        decided = reported[COCKPIT_DECIDED]
        out += sum(1 for k, v in decided.items() if k not in COCKPIT_SETTABLE or not isinstance(v, str)
                   or not DECIDED_MARK.fullmatch(v)) if isinstance(decided, dict) else 1
    if COCKPIT_LAST in reported:
        last = reported[COCKPIT_LAST]
        if not isinstance(last, dict):
            return out + 1
        out += sum(1 for k, v in last.items() if k not in COCKPIT_SETTABLE or not isinstance(v, str) or v not in COCKPIT_REASONS)
    return out


def ecr_exit_checks(t: Twin) -> List[Tuple[str, str, Dict[str, Any]]]:
    """The image transport's ECR rows of the exit (ECR's repository policy gives no cross-account or anonymous
    access, and ECR Public holds nothing): read-only, each a count or a shape."""
    n, aws = t.n, t.aws
    out: List[Tuple[str, str, Dict[str, Any]]] = []

    def add(name: str, ok: bool, **shape: Any) -> None:
        out.append((name, "pass" if ok else "FAIL", shape))

    ours = [x for x in (aws.read(listing_of("repositories")[0]) or {}).get("repositories", []) or []
            if isinstance(x, dict) and str(x.get("repositoryName", "")).startswith(ECR_NAMESPACE + "/")]
    names = sorted(str(x.get("repositoryName")) for x in ours)
    with_policy = sum(1 for name in names if aws.read(R("ecr", "get-repository-policy", "--repository-name", name)) is not None)
    add("ECR: no repository policy on a sdv-twin/ repository", not with_policy, repositories=len(names), with_a_policy=with_policy)
    registry_policy = aws.read(R("ecr", "get-registry-policy"))
    add("ECR: no registry policy", registry_policy is None, policy=registry_policy is not None)
    rules = _policy_of(aws.read(R("ecr", "describe-registry")), "replicationConfiguration", "rules") or []
    cache = (aws.read(R("ecr", "describe-pull-through-cache-rules")) or {}).get("pullThroughCacheRules", []) or []
    scan = _policy_of(aws.read(R("ecr", "get-registry-scanning-configuration")), "scanningConfiguration", "scanType")
    add("ECR: no replication rule and no pull-through cache rule", not rules and not cache, replication_rules=len(rules),
        pull_through_cache_rules=len(cache), scan_type=scan if isinstance(scan, str) and re.fullmatch(r"[A-Z_]{1,32}", scan) else "(not in its form)")
    public = (aws.read(R("ecr-public", "describe-repositories", "--region", GLOBAL_REGION)) or {}).get("repositories", []) or []
    add("ECR Public holds no repository", not public, count=len(public))
    immutable = sum(1 for x in ours if x.get("imageTagMutability") == "IMMUTABLE")
    aes = sum(1 for x in ours if _policy_of(x, "encryptionConfiguration", "encryptionType") == "AES256")
    add("ECR: the repositories are exactly the expected ones, IMMUTABLE, AES256",
        names == sorted(ecr_repositories(n)) and immutable == len(ours) and aes == len(ours),
        expected=len(ecr_repositories(n)), listed=len(names),
        immutable=immutable, aes256=aes)
    return out


def pull_exit_checks(t: Twin) -> List[Tuple[str, str, Dict[str, Any]]]:
    """The image transport's pull-identity rows of the exit: the pull role's trust and policy, the alias, the pull policy, each
    as rendered (their steps' own judges), and the pull certificate carrying the pull policy and no other."""
    n = t.n
    out: List[Tuple[str, str, Dict[str, Any]]] = []

    def judged(name: str, step_id: str) -> None:
        present, diffs = observe(t, t.render(t.step(step_id), strict=False))
        out.append((name, "pass" if present and not diffs else "FAIL", {"read": present, "as_rendered": present and not diffs}))

    judged("the pull role: its trust and its policy as rendered", "pull-role")
    judged("the role alias: the pull role, %d s" % ROLE_ALIAS_SECONDS, "role-alias")
    judged("the pull policy as rendered", "pull-policy")
    cert = t.state.fact("pull_certificate_id")
    if cert is None:
        out.append(("the pull certificate carries the pull policy and no other", "not-run", {"why": "the state holds no pull certificate"}))
    else:
        attached = sorted(str(p.get("policyName")) for p in
                          (t.aws.read(R("iot", "list-attached-policies", "--target", n.arn("iot", "cert/" + cert))) or {}).get("policies", []) or [])
        out.append(("the pull certificate carries the pull policy and no other", "pass" if attached == [n.pull_policy] else "FAIL",
                    {"policies": len(attached), "the_pull_policy": n.pull_policy in attached}))
    return out


def cmd_exit_checks(t: Twin, capture: Path, min_vss_keys: int, athena_paths: Optional[Path]) -> int:
    if capture.exists() and any(capture.iterdir()):
        refuse("capture-not-empty", "the capture directory holds something: captures are not mixed")
    results = exit_checks(t, min_vss_keys, athena_paths)
    staging = t.state_dir / "exit-checks"
    if staging.exists():
        for old in staging.iterdir():
            old.unlink()
    summary = {"v": 1, "at": now(), "checks": [{"check": name, "result": verdict, "shape": shape} for name, verdict, shape in results],
               "separate": ["the tree-side test (tests/test_no_real_identifiers.py)", "twinctl branch-scan"]}
    write_atomic(staging / "exit-checks.json", dump(summary).encode("ascii"))
    try:
        REDACT.copy_tree(staging, capture, OUT.literals)
        left = REDACT.scan(capture, OUT.literals)
    except REDACT.RedactError as e:
        refuse("capture-refused", "the redactor refuses the capture (%s): a stop, not a retry" % e)
    for name, verdict, shape in results:
        say("  %-8s %s  %s" % (verdict, name, json.dumps(shape, sort_keys=True)))
    say("  %-8s the leak scan of the capture (%d finding(s))" % ("pass" if not left else "FAIL", len(left)))
    bad = [name for name, verdict, _shape in results if verdict != "pass"]
    if bad or left:
        say("exit-checks: NOT met: %d check(s) did not pass or did not run. The tree-side test and `twinctl branch-scan` are separate."
            % (len(bad) + (1 if left else 0)), err=True)
        return EXIT_REFUSED
    say("exit-checks: every read-only check passed; the capture is %s. The tree-side test and `twinctl branch-scan` are separate." % capture)
    return EXIT_OK


# --------------------------------------------------------------------------------------------------- the command line

class _Unreadable(Exception):
    pass


def typed_state(words: Sequence[str]) -> str:
    """The state directory a command line names by `--state DIR` or `--state=DIR`, read from its words: for a line that
    could not be read as a whole (an option after the command's word, a misspelt one beside it), whose options argparse
    gives nobody. The last one typed, as argparse takes it; "" when there is none."""
    found = ""
    for i, word in enumerate(words):
        if word == "--state" and i + 1 < len(words):
            found = words[i + 1]
        elif word.startswith("--state="):
            found = word[len("--state="):]
    return found


UNRECOGNIZED = "unrecognized arguments: "
AMBIGUOUS_OPTION = "ambiguous option: "
# a word argparse quotes as Python does (in single quotes, or in double ones when it holds a single quote; a backslash escapes),
# after the two forms that quote one: a value it calls invalid, and an argument given by `=` to an option that takes none
QUOTED_WORD = re.compile(r"(invalid [A-Za-z ]{1,40}: |ignored explicit argument )(?:'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\")")


def said_unreadable(message: str) -> str:
    """What is printed of argparse's own message for a line it could not read. It quotes the words that were typed, and at
    this point no literal is loaded that could mask one (a state directory typed after the command's word, a profile's
    name after an option nobody knows). Of `unrecognized arguments: ...` the OPTIONS' names stay, cut at `=`, and every
    other word is counted and not printed; of `ambiguous option: ...` the option as typed is cut at `=` too; a word it
    calls invalid, and an argument it says an option ignored, are not printed either. The command's own words (the
    choices it lists, the options an ambiguous one could match) stay."""
    if message.startswith(UNRECOGNIZED):
        words = message[len(UNRECOGNIZED):].split(" ")
        options = [w.split("=", 1)[0] for w in words if w.startswith("-")]
        rest = len(words) - len(options)
        return (UNRECOGNIZED + " ".join(options) + (" and " if options and rest else "")
                + ("%d word(s) that are not printed" % rest if rest else "") + "; no value typed is printed")
    if message.startswith(AMBIGUOUS_OPTION):
        # the option as typed, " could match ", the options' names: what follows its `=` may hold those words too
        said = message[len(AMBIGUOUS_OPTION):]
        typed, sep, matches = said.rpartition(" could match ")
        name = re.split(r"[=\s]", said, maxsplit=1)[0]
        if sep and typed == name:
            return message
        return AMBIGUOUS_OPTION + name + "=(the word is not printed)" + (" could match " + matches if sep else "")
    return QUOTED_WORD.sub(lambda m: m.group(1) + "(the word is not printed)", message)


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise _Unreadable(message)


def parser() -> argparse.ArgumentParser:
    ap = _Parser(prog="twinctl.py", description="The twin's create and teardown driver. Everything it prints is redacted; state, renders "
                                                "and captures live outside every work tree.")
    ap.add_argument("--state", metavar="DIR", help="the state directory (default: TWIN_STATE)")
    ap.add_argument("--render", metavar="DIR", help="the render directory (default: TWIN_RENDER, else <state>/render)")
    ap.add_argument("--rehearsal", action="store_true", help="the rehearsal's set: the kinds that need no service role, under rehearsal names")
    sub = ap.add_subparsers(dest="command", required=True, parser_class=_Parser)
    sub.add_parser("literals")
    sub.add_parser("build-breaker")
    rc = sub.add_parser("recover")
    rc.add_argument("step")
    rc.add_argument("--approve", metavar="STEP:HASH")
    b = sub.add_parser("baseline")
    b.add_argument("--again", action="store_true")
    p = sub.add_parser("plan")
    p.add_argument("--no-cli", action="store_true", help="check the documents only; the calls are not given to the CLI")
    a = sub.add_parser("apply")
    a.add_argument("step")
    a.add_argument("--approve", metavar="STEP:HASH")
    uc = sub.add_parser("update-code", help="the function's code replaced in place by the zip at TWIN_BREAKER_ZIP")
    uc.add_argument("step", choices=["function"])
    uc.add_argument("--approve", metavar="function-code:HASH")
    ucf = sub.add_parser("update-config", help="the function's time-out and environment replaced in place by the breaker's set")
    ucf.add_argument("step", choices=["function"])
    ucf.add_argument("--approve", metavar="function-config:HASH")
    ual = sub.add_parser("update-alarms", help="the thresholds of a step's alarms replaced in place by their render's")
    ual.add_argument("step", nargs="?", default="alarms", choices=UPDATED_ALARMS)
    ual.add_argument("--approve", metavar="STEP:HASH")
    upo = sub.add_parser("update-policy", help="a device policy's new text as its default version, in place")
    upo.add_argument("step", choices=list(DEVICE_POLICY_STEPS))
    end = upo.add_mutually_exclusive_group()
    end.add_argument("--back", action="store_true", help="the version before is the default again, the new one deleted")
    end.add_argument("--done", action="store_true", help="the version before is deleted")
    upo.add_argument("--approve", metavar="STEP:HASH")
    uru = sub.add_parser("update-rule", help="the storage rule's new SQL in place, inside a planned cut")
    uru.add_argument("--back", action="store_true", help="the SQL the rule had before")
    uru.add_argument("--approve", metavar="rule:HASH")
    sub.add_parser("status")
    tr = sub.add_parser("trip")
    tr.add_argument("--capture", metavar="DIR")
    sub.add_parser("restore")
    td = sub.add_parser("teardown")
    td.add_argument("step", nargs="?")
    td.add_argument("--approve", metavar="STEP:HASH")
    vg = sub.add_parser("verify-gone")
    vg.add_argument("step", nargs="?")
    bs = sub.add_parser("branch-scan")
    bs.add_argument("--repo", metavar="DIR", help="the checkout to search (default: this one)")
    bs.add_argument("--base", default="origin/main", help="the history is searched after this commit")
    bs.add_argument("--rev", default="HEAD")
    bs.add_argument("--record", help="the record commit, on its own branch")
    ec = sub.add_parser("exit-checks")
    ec.add_argument("--capture", metavar="DIR", required=True)
    ec.add_argument("--min-vss-keys", type=int, default=1)
    ec.add_argument("--athena-paths", metavar="FILE")
    pu = sub.add_parser("push", help="an image into the twin's repository by digest")
    pu.add_argument("--app", choices=list(ECR_APPS), help="an app's push: with --version, --arch and --config-digest")
    pu.add_argument("--version", metavar="X.Y.Z")
    pu.add_argument("--arch", choices=["arm64"])
    pu.add_argument("--store-id", required=True, metavar="ID")
    pu.add_argument("--config-digest", metavar="CFG")
    pu.add_argument("--statement", metavar="FILE", help="a release statement's push: its file, as sign_release.py wrote it")
    pu.add_argument("--docker", default="docker", metavar="PREFIX", help="docker's argv prefix, split as a POSIX shell splits words")
    pu.add_argument("--approve", metavar="push:HASH")
    ecf = sub.add_parser("ecr-config", help="the pulling host's file")
    ecf.add_argument("--out", metavar="FILE", required=True)
    sub.add_parser("spend", help="the twin-only budget's spend against the cap, read only")
    cd = sub.add_parser("cockpit-desired", help="one cockpit key into the desired state of the config shadow (of wish once its step is made)")
    cd.add_argument("--key", required=True)
    what = cd.add_mutually_exclusive_group(required=True)
    what.add_argument("--value")
    what.add_argument("--clear", action="store_true")
    cd.add_argument("--car", type=int, choices=list(FLEET_CARS))
    cd.add_argument("--approve", metavar="cockpit-desired:HASH")
    se = sub.add_parser("select", help="the image_id a car installs, into the desired state of the config shadow (of wish once its step is made)")
    se.add_argument("--image-id", required=True, metavar="sha256:HEX")
    se.add_argument("--car", type=int, choices=list(FLEET_CARS))
    se.add_argument("--approve", metavar="select:HASH")
    for ca in (sub.add_parser("export-car", help="everything held about one car, copied to this PC"),
               sub.add_parser("erase-car", help="everything held about one car, erased")):
        ca.add_argument("--car", type=int, choices=list(FLEET_CARS), help="a fleet car (default: the twin's own)")
        ca.add_argument("--thing", metavar="NAME", help="the car's thing, for a car that is torn down: held to the names this state recorded")
        ca.add_argument("--until", metavar="YYYY-MM-DDTHH:MM:SSZ", help="what was stored by then (default: now; the approval takes the one printed)")
        ca.add_argument("--approve", metavar="STEP:HASH")
    return ap


def stop_literals(t: Twin) -> Dict[str, List[str]]:
    """What a stop is redacted with when the literals file cannot be used: the names file's and the state's own values,
    LESS ANY THE REDACTOR CANNOT TAKE AS A LITERAL (a value one of its masks spells, the kinds' own among them: a role
    renamed to `operator-role`). `twinctl literals` refuses such a name when a twin is set up; a stop is not held to
    the role or the profile, so it can meet one that never went through that check, and it is not ended by a name it
    only has to keep off the terminal. Such a value is a word the redactor itself writes: it is not masked."""
    own = t.own_literals()
    try:
        # A FILE THAT CAN BE READ AND IS ONLY BEHIND STILL GIVES ITS KINDS, the owner's own among them (a name that must never
        # leave this machine, a kind added by hand: neither the names file nor the state holds those). Under another role
        # or profile the file is always behind, and a stop then printed such a value. A file the redactor does not take
        # gives nothing.
        REDACT.load_literals(t.top)
        held = json.loads((t.top / REDACT.LITERALS_FILE).read_text(encoding="utf-8"))["literals"]
        for kind in sorted(held):
            own[kind] = list(dict.fromkeys(own.get(kind, []) + [v for v in held[kind] if isinstance(v, str)]))
    except (REDACT.RedactError, OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    masks = set(REDACT.MASKS) | {"<%s>" % kind for kind in own} | {"<local>"}
    kept = {kind: [v for v in values if _usable_literal(v, masks)] for kind, values in own.items()}
    return {kind: values for kind, values in kept.items() if values}


# The commands whose every run reads the account and changes nothing in it: the caller's identity is their first call.
# `apply`, `update-code`, `update-config`, `teardown`, `recover` and `trip` read it themselves, before their first call, and only where they send one
# (a render that is only printed sends nothing); `plan`, `literals`, `build-breaker` and `branch-scan` send no call at all.
READS_THE_CALLER_FIRST = ("baseline", "status", "restore", "verify-gone", "exit-checks")


def run(args: argparse.Namespace) -> int:
    state_value = args.state or os.environ.get("TWIN_STATE", "")
    if args.command == "trip":
        # THE STOP'S FILE COMES FIRST: before the first line below that can refuse, so that no ending of a trip leaves the
        # owner with a refusal and no calls. It never refuses and never raises.
        hand_first(state_value, bool(args.rehearsal))
    if args.command == "cockpit-desired":
        cockpit_desired_payload(args.key, args.value, args.clear)          # refused before anything is read or printed
        if args.rehearsal:
            refuse("cockpit-desired-rehearsal", "the rehearsal's thing has no config shadow and its teardown deletes only its own: "
                   "cockpit-desired writes the twin's thing or a fleet car's; nothing was printed or sent")
    if args.command == "select":
        select_id(args.image_id)                                            # refused before anything is read or printed
        if args.rehearsal:
            refuse("select-rehearsal", "the rehearsal's thing has no config shadow and its teardown deletes only its own: select writes "
                   "the twin's thing or a fleet car's; nothing was printed or sent")
    if not state_value:
        refuse("state-unset", "no state directory: --state DIR or TWIN_STATE, a directory outside every work tree")
    state_dir = outside(state_value, "state directory")
    OUT.name(state_dir, "<state>")
    render_value = args.render or os.environ.get("TWIN_RENDER", "")
    render_dir = outside(render_value, "render directory") if render_value else None
    OUT.name(render_dir if render_dir is not None else state_dir / "render", "<render>")
    if args.command == "branch-scan":
        return cmd_branch_scan(state_dir, Path(args.repo) if args.repo else REPO, args.base, args.rev, args.record)
    capture = None
    if getattr(args, "capture", None):
        capture = outside(args.capture, "capture directory")
        OUT.name(capture, "<capture>")
    state_dir.mkdir(parents=True, exist_ok=True)
    t = Twin(state_dir, render_dir, args.rehearsal, stop=args.command == "trip")
    for key in PATH_KEYS:
        if key in t.n.v:
            OUT.name(os.path.expanduser(t.n.v[key]), "<%s>" % key.lower().replace("twin_", "").replace("_", "-"))
    hold_names(t, args.command, bool(getattr(args, "again", False)))
    if args.command == "literals":
        t.write_literals()
        return EXIT_OK
    try:
        t.load_literals()
    except TwinError as e:
        if args.command != "trip":
            raise
        # the stop is not refused for a literals file: what it prints is redacted with the names file's and the state's own
        # values, which is what the file would hold of them; the file itself is `twinctl literals`' to write
        OUT.use(stop_literals(t))
        t.lacks.append("the literals file is missing or behind (%s): this stop goes on with the names file's and the state's own "
                       "values; `twinctl literals` writes the file" % e.name)
    if args.command in READS_THE_CALLER_FIRST:
        require_caller(t)
    if args.command == "build-breaker":
        return cmd_build_breaker(t)
    if args.command == "recover":
        return cmd_recover(t, args.step, args.approve)
    if args.command == "baseline":
        return cmd_baseline(t, args.again)
    if args.command == "plan":
        return cmd_plan(t, args.no_cli)
    if args.command == "apply":
        return cmd_apply(t, args.step, args.approve)
    if args.command == "update-code":
        return cmd_update_code(t, args.approve)
    if args.command == "update-config":
        return cmd_update_config(t, args.approve)
    if args.command == "update-alarms":
        return cmd_update_alarms(t, args.approve, args.step)
    if args.command == "update-policy":
        return cmd_update_policy(t, args.step, args.back, args.done, args.approve)
    if args.command == "update-rule":
        return cmd_update_rule(t, args.back, args.approve)
    if args.command == "status":
        return cmd_status(t)
    if args.command == "trip":
        return cmd_trip(t, capture)
    if args.command == "restore":
        return cmd_restore(t)
    if args.command == "teardown":
        return cmd_teardown(t, args.step, args.approve)
    if args.command == "verify-gone":
        return cmd_verify_gone(t, args.step)
    if args.command == "exit-checks":
        assert capture is not None
        return cmd_exit_checks(t, capture, args.min_vss_keys, Path(args.athena_paths) if args.athena_paths else None)
    if args.command == "push":
        return cmd_push(t, args.app, args.version, args.arch, args.store_id, args.config_digest, args.docker, args.approve, args.statement)
    if args.command == "ecr-config":
        return cmd_ecr_config(t, args.out)
    if args.command == "spend":
        return cmd_spend(t)
    if args.command == "cockpit-desired":
        return cmd_cockpit_desired(t, args.key, args.value, args.clear, args.car, args.approve)
    if args.command == "select":
        return cmd_select(t, args.image_id, args.car, args.approve)
    if args.command in (CAR_DATA.EXPORT, CAR_DATA.ERASE):
        work = CAR_DATA.export_car if args.command == CAR_DATA.EXPORT else CAR_DATA.erase_car
        return int(work(_this(), t, args.car, args.until, args.approve, args.thing))
    raise _Unreadable("no such command")


def stop_by_hand(command: str, refusal: str = "") -> None:
    """A trip that ended before its invoke: the manual stop's four calls once more, LAST, so that the stop is never only a
    refusal. The file of them was written, and its place said, before the refusal was said (hand_first()); here it is
    named again. With no file (hand_first() said why, or the command line could not be read at all) the keys the slots
    are made of are said instead. Nothing printed here holds a value."""
    if command == "trip" and not INVOKED:
        say("trip was refused before the function was invoked. THE SAME FOUR CALLS BY HAND (sdv/cloud/README.md), under the operator "
            "profile, with the twin's own names:", err=True)
        for line in STOP_BY_HAND:
            say("  " + line, err=True)
        if HAND_FLEET:                                              # the second line, only with a fleet certificate on record
            say("and three calls for each fleet car whose certificate the state records, in the file below", err=True)
        if HAND is not None:
            say("With %s's own values, as far as the names file and the state give them, they are in %s (written before this "
                "refusal was said)." % (HAND_FOR, HAND), err=True)
        else:
            say(HAND_KEYS, err=True)
        no_cli = console_way(refusal)
        if no_cli:
            say(no_cli, err=True)


def main(argv: Optional[Sequence[str]] = None) -> int:
    global OUT, INVOKED, HAND, HAND_FLEET
    OUT = Out()
    INVOKED = False
    HAND = None
    HAND_FLEET = False
    state_dir = None
    command = ""
    try:
        args = parser().parse_args(argv)
        command = str(args.command)
        state_dir = args.state or os.environ.get("TWIN_STATE", "")
        return run(args)
    except _Unreadable as e:
        # A STOP THAT WAS MISTYPED is not left with a refusal alone either: a command line that names `trip` and cannot be read
        # gets the file first, as far as the environment names a state directory (an option of a line that cannot be read is
        # not read), then the refusal, then the four calls once more.
        words = [str(a) for a in (sys.argv[1:] if argv is None else argv)]
        typed = typed_state(words)                                  # the line's own state directory comes before the environment's
        if "trip" in words:
            hand_first(typed or os.environ.get("TWIN_STATE", ""), "--rehearsal" in words)
        say("twinctl: the command line cannot be read (%s); --help lists the commands" % said_unreadable(str(e)), err=True)
        if "trip" in words:
            stop_by_hand("trip")
        return EXIT_USAGE
    except TwinError as e:
        say("twinctl: refused: %s: %s" % (e.name, e.detail), err=True)
        stop_by_hand(command, e.name)
        return e.status
    except REDACT.RedactError as e:
        say("twinctl: refused: redaction: %s" % e, err=True)
        stop_by_hand(command)
        return EXIT_REFUSED
    except Exception as e:                                           # noqa: BLE001 - the last net: a refusal, and no trace on the terminal
        where = ""
        try:
            if state_dir and not REDACT.in_a_work_tree(Path(os.path.abspath(os.path.expanduser(state_dir))) / "x"):
                log = Path(os.path.abspath(os.path.expanduser(state_dir))) / "twinctl-error.log"
                log.parent.mkdir(parents=True, exist_ok=True)
                log.write_text(traceback.format_exc(), encoding="utf-8")
                where = "; its trace is in the state directory (twinctl-error.log)"
        except OSError:
            pass
        say("twinctl: stopped on an error no check names (%s)%s. Nothing more was done." % (type(e).__name__, where), err=True)
        stop_by_hand(command)
        return EXIT_REFUSED


if __name__ == "__main__":
    sys.exit(main())
