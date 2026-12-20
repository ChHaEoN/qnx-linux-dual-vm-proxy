# sdv/cloud: the twin's account side

The minimal cloud twin. This directory is the account side of
the twin: what creates, checks and removes the cloud resources the device side (`sdv/connector`) sends to.

The code and its tests state the rules they implement.

## What it is

The redactor, the driver and the breaker function:

| file | state | what it is |
|---|---|---|
| `redact.py` | here | What the driver prints and what it copies into a capture goes through it. It also runs the leak scanner over a capture, with the state directory's literals. |
| `twinctl.py`, `templates/`, `.env.example` | here | The create and teardown driver: standard-library Python over the AWS CLI, one step per resource, a dry run that executes nothing, each step applied only with the approval the owner gave for that step. It builds the function's zip. |
| `breaker/breaker.py` | here | The function an alarm invokes to cut the twin's traffic: one file, the standard library and the runtime's own SDK. It never restores. |
| `breaker/requirements-dev.lock` | here | The SDK for the function's second test tier, pinned by hash, for one dev venv outside every work tree. Never CI's venv, an image or the zip. |
| `burst/burst.py`, `burst/burst_link.py`, `burst/Dockerfile` | here | The breaker's burst tool, test only: its own image, never pinned; `burst/README.md` says what it does and is bounded by. |
| `twinctl.py` (the ECR and pull steps, `push`, `ecr-config`), `ecrlogin.py` | here | The account side of the image transport: the twin's private repositories, the Orin's pull identity through the IoT credential provider, the push by digest, and the pulling host's login. Below, "The image transport". |

The CI recipe type-checks this directory.

## The driver (`twinctl.py`)

Every call is an argv list handed to the AWS CLI with no shell. Every JSON document a call needs is a file
of `templates/` with `@@NAME@@` placeholders: rendered, parsed back, checked, written to the render
directory and passed as `file://`. **One step table** drives every command: per step its id and its row of
the plan, the create calls, the reads that prove it, the delete calls, what it stands on, its listing, and
whether the owner makes it by hand (the five roles). One step can be adopted instead of made: IoT's own
log group, which the service makes itself once logging was ever on in the region. If it is there before the
twin, `apply` refuses it as not ours and names the owner's choice: delete it by hand, or keep it and set
`TWIN_IOT_LOG_GROUP_ADOPT=1`, after which the step only reads it and the driver never creates or deletes it.

| command | what it does |
|---|---|
| `literals` | Writes `<state>/literals.json` for the redactor. Prints nothing. Refuses a value under 8 characters and one that a search of this work tree already finds, by its position. |
| `build-breaker` | Builds the function's zip from `breaker/breaker.py` into the file `TWIN_BREAKER_ZIP` names, outside every work tree: one entry under the name the handler asks for, stored, with a fixed time and mode, so two builds give the same bytes under any Python. Prints its sha256, in hex and in the form the service reports a function's code in. Refuses a source with a carriage return, one with no handler and one that holds a literal of the state. Sends no call. The zip is held to the source: `apply function` refuses one that is not this build of the source as it stands. |
| `baseline` | Stores what every listing returns, before the first create. |
| `plan [--no-cli]` | Renders every call of every step and every call a command sends outside the table, checks every document, and gives each call to the CLI to read offline. Holds the operator role's rendered policy to every call it lists; with `--rehearsal`, whose table holds no role, the twin's policy is rendered from the same names, written nowhere, and held to the rehearsal's calls, which are sent under that role too. For a call whose sample reply fails the CLI's own validation only the options' names, the required options and each value's form were read, and `plan` names such calls by service and operation. Executes nothing. A step whose zip is not the build of the source as it stands is refused by the name `zip-not-the-source`, as apply refuses it. |
| `apply STEP` | Prints the step's calls and documents, redacted, with the render's sha256, and stops. With `--approve STEP:HASH`: the caller must be an assumed session of the operator role; read (what exists and is not ours is refused); create; read back and compare; record. One printing lets one run of the calls through. A step recorded as being deleted is not made again before `verify-gone STEP`, or its teardown run again, recorded it as deleted. Before a certificate is created its listing is read: a name there that neither the baseline nor a state knows, and nothing is created. |
| `update-code function` | Replaces the function's code in place with the zip at `TWIN_BREAKER_ZIP`, for a source change of `breaker/breaker.py` alone: printed, and run by its own approval (`--approve function-code:HASH`). Below, "Replacing the function's code in place". |
| `update-config function` | Replaces the function's time-out and environment in place with its render for the breaker's set (the fleet): printed, and run by its own approval (`--approve function-config:HASH`). Below, "The fleet". |
| `status` | The proving reads of every step as states, never values; each alarm's state, whether its actions are enabled and what they target; the function's reserved concurrency. Fails when the function's certificates are not exactly the twin's, or an ACTIVE certificate of the account is outside the twin's set. A read that is denied is said in its place and stops neither assertion; a read an assertion stands on, denied, fails it. A step that has no read at all (no id in the state) is said so, never "not found". A go-live step whose rule or certificate is read and is not live says `not live (tripped, or not made live)`: what a trip leaves is there. The function's code is held to the sha256 the state recorded when it was made. Says beside the function's line when the breaker's source has changed since the build the function was made from, or cannot be built: a word, no failure (the account runs what was approved). After the alarms' lines it prints the sha256 of the thresholds file the alarms are rendered from (`TWIN_THRESHOLDS`, as it stands): the burst tool is given that hash as `--thresholds-sha256` and refuses any other file (`burst/README.md`). A hash of the file's bytes, never a count of it. |
| `trip` | Invokes the function with the manual trip, then `status`. No approval: stopping is the safe direction. Its first act is the file of the four calls by hand, `<state>/trip-by-hand.txt`, written before anything of the trip can be refused: for this twin, as far as the names file and the state give them. With a fleet car's certificate on record, the file also holds three calls for each fleet car (its certificate INACTIVE, its connection deleted, its own policy detached), by the same rule. Where the state's names cannot be compared with the names file's, or the state cannot be read, each car's certificate is a slot there, as the twin's is. A call that lacks a value is a comment there, each open slot is said by the key its value comes from, and the certificate's id is taken from the state only when the state was made under the account, region, prefix and thing the names file gives now (a state that records no names yet, one made before its first write or one whose entry `names` was taken out on the salt-missing advice, gives its certificate with no comparison). The file's place is printed; its content, which is unredacted, never is. It is not stopped by a literals file that is missing or behind, by a state that cannot be read, by an identity that cannot be read, or by another operator role or profile than the state was made under: it is held to the account only, and a caller of another account is refused. Nor is it stopped by another bucket suffix or notice's switch: no call of a stop is made of either. No ending of a trip is only a refusal: one that ends before its invoke holds the file already, the four calls are named once more after the refusal, and where no file could be written they are printed with their slots and the keys the slots are made of. A trip that ran prints what its record says each write was answered (below). `status` follows also when the invoke failed or ended in a function error: it is the proof for the calls by hand. An invoke that was throttled is said to have met a run of the function, which runs one invoke at a time: `status` is read first. An invoke that was sent and whose answer is not known (a reply that is no JSON, a CLI cut off) is said so: the function may have run, `status` follows, and the trip is not called refused before its invoke. The caller is read once more before a trip's status: when the profile now answers for another account, no status is printed (it would be that account's all-clear) and the trip ends as a refusal. The stop needs no operator role: a names file that lost `TWIN_OPERATOR_ROLE`, or gives it in a form the driver does not take, is said by the key and the trip goes on. In the file a call is written without `--profile` where the names file gives none in its form (the profile is then the shell's, as in the plan's own four calls), a comment gives the read that finds the certificate's id where the state does not give it, and a rehearsal's trip says in the file's head and on the terminal that the file is the rehearsal's set's (one file name serves both: a trip of the twin writes the twin's again). When the write could not take the file's place, the file it got as far as (`trip-by-hand.txt.tmp`) is named if it holds this run's calls whole. A command line that names `trip` and cannot be read gets the file too, in the state directory it names by `--state` or by `TWIN_STATE`; of the words it could not read only the options' names are printed, each as typed up to its `=`. With no CLI that runs, the plan's console way is named after the calls. |
| `restore` | Renders the three reverse calls and their proofs for the owner to run. Refused while a breaker alarm is missing, in ALARM, or has its actions disabled. With a fleet car's certificate on record, it also gives one call for each fleet car of the set, its policy attached again; it never makes a fleet certificate ACTIVE (below, "The fleet"). |
| `teardown [STEP]` | The table in reverse, one approved step at a time, each with its precondition. Emptying the bucket is the step `bucket-objects`, approved for exactly what is listed at that moment. No file a create took its content from has to be there still. A render that stands on a value the state has lost (the certificate's id) is refused whatever it holds, and a step with nothing to read is never called "read back, not found". A create call whose reply was lost, or was an error, is not taken for one that never went through (below). |
| `recover STEP` | Puts the certificate's id back into a state that lost it, from a reply file the driver itself wrote under the state directory: never a typed id. Printed and approved like a step; it sends reads only. |
| `verify-gone [STEP]` | Read-only: nothing recorded is found by name, no listing holds a name the baseline lacks, the tag query is empty. A listing that says there is more of it is refused, here as in every read. A step that has no read at all is said so, never "not found". |
| `branch-scan` | Each literal of the state searched in the files git tracks or does not ignore, in the history's patches and in the commit messages. The one command that runs git. |
| `exit-checks` | The exit's read-only checks, each reduced to a count or a shape, redacted into a capture directory. |
| `spend` | With `TWIN_BUDGET=1` (below, "The twin-only budget"): read-only, the twin-only budget's spend against the cap of US$10. Sends the caller's read, `budgets describe-budget` and one `ce get-cost-and-usage` (the month to date, unblended, under the twin's tag, by service), and nothing else. Prints the budget's state and approved render, the period and the cap, the actual and its share of the cap, the forecast, when the budget was last changed (Budgets gives no time for its amounts), the cost by service under the tag, the twin's services not seen under it, and a verdict in four bands, at a half, four fifths and the whole of the cap (`SPEND_BANDS`). Refused, each by its name and with no value, on a budget not recorded `verified`, a render that is not the one the budget was approved under, a budget that reads otherwise than its render, an amount not in USD or not a decimal string, and a reply that says there is more. Never prints the account, a name of the names file, the notice address or an ARN. |

`--rehearsal` gives the same commands the rehearsal's set: the kinds that need no service role, under the
prefix and two more letters, in a state of their own.

**The script cannot tell who typed an approval.** It checks that the approval names this step, that its
hash is the hash of the render as it is now, that this render was printed before, and that it has let no
run of calls through since it was last printed. A render that did not change has the same hash, so a step
that is created, deleted and created again is printed three times: the first approval, given again, is
refused, and so is a second run of an action. Reading a step again with the approval it was made with
sends nothing and is allowed. The rule stays outside the script: `--approve` is passed for a step only
after the owner said yes to that step.

**The files a create uploads.** The function's zip and the certificate's signing request are covered by their
content, not by their path: the file's sha256 is in the render's hash, is printed with the render and is
recorded in the state when the step is made. A file replaced after the printing is another render, and the
approval that was given is refused. The zip is also held to the source: when its sha256 is not that of the zip
`build-breaker` would write from `breaker/breaker.py` as it stands (built bytes against built bytes: no path,
no time), `apply function` prints the render with that word and without an approval line, records nothing as
shown, and refuses `zip-not-the-source`, with an approval or without; `twinctl build-breaker` builds it again.
The function is afterwards held to the recorded hash, whatever lies at the path then; `status` says beside it
when the zip at the path is no longer that one. A step that stands, printed and approved again with another
file at the path, is not answered "already made, as rendered": the render that was approved names a file the
step was not made from, `apply` says so and refuses, and the way to the new file is the step's teardown and a
new apply. For the function's zip after a source change of `breaker/breaker.py` alone, `twinctl update-code function`
(below) replaces the code in place instead of the teardown. Not held: the file is read once for the hash and again
by the CLI inside the one run that sends the call. For the zip the read-back catches a change in between; for the
signing request nothing does.

**Replacing the function's code in place.** `twinctl update-code function` is for a source change of
`breaker/breaker.py` alone, built again with `build-breaker`. It replaces the code of the function that stands with
the zip at `TWIN_BREAKER_ZIP` and changes nothing else: the function's name, ARN, role, configuration, reserved
concurrency, resource policy and alarms are in no call of it. It prints its render as `apply` does
(`lambda update-function-code` with that zip, the CLI's wait until the update is complete, the read-back of the
function, the zip's sha256 in both forms and the render's hash) and runs only with `--approve function-code:HASH`,
one run per printing. It refuses, each by its name and before any write: the function's step not recorded as made,
or the function not found in the account; a zip that is not the source's build (`zip-not-the-source`, as
`apply function` refuses it); the zip the function was made from (`nothing-to-update`); any difference of the
function from its render but its code, which it prints; a caller that is not the operator role.

- Read back with the new zip's CodeSha256, the state records that zip as the function's input, so `status` reads the
  function as rendered and no longer says that the source changed. `function-status` and the dry trip are recorded
  as needing to run again (`stale`, and `status` says so beside each). What stood on the code that was there is
  taken back with them, as when the function is made anew ("A record does not outlive what it stood on", below):
  the alarm tests and `reattach-policy` are `stale` too, and a step that needs one is refused until it ran again
  (go-live among them). They run again, each by its own approval, before the twin is relied on; on a twin that is
  live the dry trip and each alarm test cut as a trip does, and `twinctl restore` gives the calls that make it live
  again.
- A call that fails, or whose reply is lost, leaves the function recorded as `updating` with the call on record.
  Nothing is retried and no step that needs the function is applied (`trip` still runs); `status` or a new
  `update-code function` reads the function's code and settles the record to the zip it is, or, when it is neither,
  `update-code` refuses (`update-unsettled`) and `status` says so. It reads the function's `LastUpdateStatus` first, the
  field the update's wait judges: `InProgress` is refused (`update-in-progress`), the record stays `updating`, nothing
  is sent, and `status` says "not settled (update-in-progress)"; `Failed` settles to the zip the function was made from
  (the previous code runs, whatever `CodeSha256` says), and `status` then reads the function as DIFFERS when the service
  reports the attempted code; `Successful`, or no value, is judged by `CodeSha256` alone. The three values and their
  meaning are from the service's documentation as remembered, not read from a live account: what the real service
  answers is not established.
- The operator role needs `lambda:UpdateFunctionCode` on the function. Its render holds that action while an update
  is due (the function stands on another zip than the source's build) or once one is on record, and only then, so
  that no other render moves. `plan` then gives the update's calls to the CLI and holds the policy to them, and says
  that a role made from an earlier render lacks the action; `status` reads that as the operator role's policy not
  being the render. Changing the role in the account is the owner's, by hand (IAM), from the render
  `twinctl apply operator-role` prints, which then reads it. Without the action the service refuses the call (from
  memory of IAM), and the record settles back to the zip the function was made from.
- Its time-out and its environment are changed in place by `twinctl update-config function`, its sibling for the
  breaker's set (below, "The fleet"), which holds the code fixed as this command holds those two. Any other
  change of the function (its role, its memory, its runtime) is still the step's teardown and a new apply, after which
  `function-status` and the dry trip run again.

**A create whose reply is lost, or is an error.** Every create call is on record before it is sent, and it
stays there however it ended. A call whose reply was lost (a reply that is no JSON, a CLI that was cut off,
a run that ended there) is therefore not taken for one that never went through, and neither is a call the
service answered with an error: an error does not say that nothing was made (a 5xx can come after the work
was done), and which error codes are certain refusals is written from memory, so none is trusted. This
matters for the certificate alone, which is read by an id only a reply gives. With such a call on record
and no id:

- `apply certificate` is refused (half made), so no second certificate is made on top of the first;
- `teardown certificate` reads the certificates' listing. A name there that neither the baseline nor the
  state knows, and it is refused (`nothing-to-read`); none, and the record is taken back on that read. So a
  create that was only throttled costs two calls, the caller's identity and the listing, before its record
  is taken back; no record with a call on it is taken back unread;
- that verdict rests on one read of a listing, and whether a listing shows at once what was just made is
  not established. So `apply certificate` reads the same listing before it creates, and refuses
  (`listed-not-ours`) while it holds a name neither the baseline nor a state knows: no second certificate
  is made on top of one a lost create had made. What that one made is deleted by hand (below) before the
  step is applied again;
- when a reply file in the state directory holds the id (the state was put back from an older copy; the run
  ended between the reply and its record), `recover certificate` puts it back. The id comes from that file
  and from nowhere else, and it is recorded only once the account showed exactly one certificate the replies
  name, with its own reply's PEM, not in the baseline, and attached to the twin's thing when the state
  records the attachments;
- when no reply holds it, by hand: `verify-gone` lists what the account holds beyond the baseline; the
  certificate a lost create made is INACTIVE and attached to nothing, and is deleted in the console; the
  teardown above then takes the record back. `state.json` is not edited for this.

**Where things live.** The names file (`names.env`; `.env.example` here is its template), the literals,
the state, the baseline, the approvals, every raw reply, the renders and the file of the four calls by hand
that a trip writes (`trip-by-hand.txt`, unredacted) are in the state directory, outside every work tree. A
state, render or capture directory inside one is refused before anything is made, found by walking up for
`.git` and never by running git. `TWIN_REGION` is any region but one: `us-east-1` is refused where the
names are read (`names-region-not-taken`), by the key and never by the value, because the bucket's create
passes a LocationConstraint, which the service refuses for that region, and the exit's check of the
account's Block Public Access reads a second time through it.

**The caller.** Every command that sends a call reads the caller's identity first and is refused unless it
is an assumed session of the operator role the names file names, in the names file's account. That holds for
the commands that only read (`baseline`, `status`, `restore`, `verify-gone`, `exit-checks`, an owner-made
step's reads) as for the ones that write: a profile is repointed in the CLI's own configuration without any
approval, and a read that another account answers is a wrong verdict on this one. `trip` alone is held to
the account only and goes on when the identity cannot be read. The runner itself sends nothing but that one
read until it was made.

**The names a state was made under.** A render is printed with every name masked, so nothing the owner
approves shows which bucket a delete goes to. The state therefore records, as salted fingerprints, the
account, the region, the prefix, the thing and the bucket's suffix it was made under, and with them the
operator role, the profile and the notice's switch. Under any other value every command is refused by the
key's name, never by a value. One exception: `trip` is not held to the
role or to the profile. Under another of either it goes on, under the profile the names file gives now, and
says so. The same holds for the bucket's suffix and the notice's
switch, of which no call of a stop is made. Under another account, region, prefix or thing it is refused like
every command, with its file of the four calls written first. After a trip under a renamed profile or role, `trip`
is the only command that runs: `status`, `restore` and `teardown` stay refused (`names-changed`) until the
names file gives the names of the state again, which for a profile means that the CLI's own configuration
answers under the old profile name once more. Until then the status that the trip itself printed is the one
proof at hand. When nothing is recorded as standing, `literals`
and then `baseline --again`
take new names, with a baseline of their own and no step recorded; the role and the profile are also in
every render's hash, so an approval printed under one is none under another. Row 19's three keys are not
bound, since they are given while the twin stands: once its alarm is recorded as made, its steps stay in
the table whatever the names file says. With the state directory's `salt` gone, every command is refused as
`salt-missing`; the driver's docstring says the way back.

**A record does not outlive what it stood on.** An action's `done` and an owner-made step's `verified` are
records of the function, the certificate and the alarms as they were then. When a step is deleted or made
anew, every such record that stands on it, directly or through other steps, becomes `stale`, and a step
that needs it is refused until it was applied again: go-live does not pass on a dry trip that another
function ran. An action's `done` is the record of its last run: applied again, a run that does not come to
its end (a call that fails, an invoke that ends in a function error, a reply that cannot be read) takes the
earlier record back to `stale`, with every record that stands on it, until the action ran to its end again.
A manual `trip` whose invoke ends in a function error takes the dry trip's `done` back the same way: it is a
run of the same invoke. An invoke the service refused changes no record, and a trip that ran clean puts none
back: `apply dry-trip` does.

**What a trip's record says of its writes.** `apply dry-trip` and `trip` print, from the function's own record
in the state directory, what each write was answered: the rule's disable, each certificate's deactivation and
detach, each connection's delete. Only a write word is printed (`ok`, `answered`, `answered:<code>`,
`refused`, `failed`, `not-attempted`, `no-client-connected`, `unavailable`), with counts; a record that holds
anything else in a word's place is said to be read by hand. The dry trip is where each API first shows what it
answers when its work is already done, and the function counts a write the service answered with an error as
done when its read-back shows the cut: that line is where it is seen. A run that ends in a function error is
said by the error's kind (the function's own `BreakerError`, or the runtime's) and by the name of the file its
message is read in. The function's own failure message is printed too, and only it: when the error's type is
exactly `BreakerError` and every clause of the message is, whole, one of the function's own sentence forms (a
table in `twinctl.py`, held equal to `breaker.py`'s source by a test), with as many clauses as its head
counts. Any other type, and any message with one clause outside the table, stays the sentence that says where
it is read by hand: no value of the function's environment and no control character reaches the terminal by
that road. In the one slot of the table that is neither a fixed word nor a count, the class's name in the
sentence for an error no step names, the table holds the form the name of an error's class has (it ends in
`Error` or `Exception`), which no name the driver forms for the twin has; a name of the twin that had that
form is held back by the redactor, through which everything printed goes, and not by the table.

**The operator role's policy and the driver's own calls.** The owner makes the operator role by hand from
the render, so `plan` holds that render to every call it lists: each call needs an action the policy allows
and no Deny statement names. An explicit Deny wins; a condition is judged where the call itself settles it
(the protocol of a subscription, the principal of an invoke grant, the service a role is passed to), and a
condition that cannot be settled counts against the call. Resources are not matched, and every action name
is written from memory, as the templates' own are: `plan` knows which actions a call needs, not which
resources an action is authorised on. So the Glue statement passed it without the user-defined-function
resource that the delete of the database is authorised on; a reading of the service authorization
reference found that, and a test of the rendered statement holds it. A test holds that no command sends a
call `plan` does not list.

**What the offline validation is, and is not.** `plan` asks the CLI itself to read each call
(`--generate-cli-skeleton output`) with no AWS variable of the caller, two empty credential files, instance
metadata off, and the endpoint and the proxies pointed at a closed local port, and only after a real call
under those settings failed. That catches a missing or unknown argument, a wrong type and a parameter file
that is not there. It does not catch a bad enum value or broken JSON inside a string argument, which is why
`plan` checks each document itself: its action set is the expected one, and no Allow statement holds a
wildcard that is not on the one list of exceptions in the driver. Two limits of the CLI were seen: the
commands that take an output file (a function's invoke, a shadow's read or delete) know no skeleton, so
their arguments are read by nothing before the account does; and for many calls the CLI's own sample reply
fails the CLI's own validation, which the driver tells from a refusal of the arguments line by line (a member
that is missing or unknown in a document the call gave by file or as a structure is the call's own refusal).
For such a call only the options' names, the required options and each value's form were read: the service
model's validation of the call's own arguments never ran, whatever documents the call carries. `plan` names
these calls by service and operation, no value, on a line before its summary and in `plan.json`
(`read_names_and_forms_only`).

**A listing is whole or it is refused.** The CLI follows the pages of most listings by itself. For three of
the driver's it has no paginator (Firehose's streams, Athena's workgroups, a thing's named shadows), and
the driver follows no page. A reply that carries a token or a flag that says there is more is refused
wherever it is read: `verify-gone` does not say "gone" on half a listing.

**Encoded reply fields.** No call asks a function's invoke for its log tail: the runner refuses any argv
that holds `--log-type`. `ENCODED_REPLY_FIELDS` in the driver is the one list of reply fields that carry
encoded text (`LogResult` first); a reply that holds one is refused before anything of it is copied into a
capture, and only the replies on the driver's own list are ever copied. A refusal of the redactor for
encoded text is a stop, not a retry. Of a function error only its kind goes into a capture, unless its
message is the function's own in its own sentence forms: the rule of the terminal, held for the copy. The
whole payload stays in the state directory.

**The tests** (`tests/test_sdv_cloud.py`) drive a stand-in for the CLI written in Python
(`tests/twin_stub_aws.py`): one account in a JSON file, three logs of what arrived. Its replies are
written from memory of the service's documentation, so the tests show the driver consistent with that
reading, never the reading itself. An invoke of the function runs the handler of `breaker/breaker.py` out
of the zip the function was created from, over fake clients that act on the stand-in's own account.
`tests/test_sdv_cloud_fleet.py` drives the same stand-in, with update-code's two calls and
update-function-configuration added in each test's own directory; it holds the fleet's steps, the breaker's set,
update-config and its settle, fleet-active-k's checks, status's assertions, and one whole life through the table's steps; it
takes most of the cloud tests' time.

## The breaker (`breaker/breaker.py`)

On a rate alarm the function disables the topic rule, sets every twin certificate
INACTIVE, deletes the client's connection and detaches the device policy, and it never restores. No call
that enables, attaches or activates exists in the file. Its role allows no enabling and no attaching; it
must hold iot:UpdateCertificate to deactivate, which IAM cannot narrow to INACTIVE, so that the function
never activates is held by this code (the one literal INACTIVE) and by a test. Restoring is the owner's,
by hand, with `twinctl restore`.

- **What it acts on** comes from four environment variables the driver sets when it creates the function
  (`TWIN_CERTIFICATE_ARNS`, `TWIN_CLIENT_IDS`, `TWIN_RULE`, `TWIN_POLICY`) and from nowhere else. IAM scopes
  the detach to the certificate, never to the policy, so the code selects the policy, by the environment's
  name alone. A test holds the operations the file calls to exactly the role's actions, each on the
  resource its call names.
- **One policy, or the pairs** (the fleet). `TWIN_POLICY` is one name, the policy of every certificate (the
  one-car twin), or exactly one name per entry of `TWIN_CERTIFICATE_ARNS`, in its order: each certificate's own
  policy is detached from it, and the read-back lists each distinct policy once and judges each certificate against
  its own policy's targets. The pairs are counted over the certificate list's entries as given (an entry that is no
  certificate's ARN among them, its pair passed over) and made before a repeated entry is dropped. Any other count,
  an empty entry, or one certificate given with two policies is a failure, and no detach is attempted: a pairing is
  never guessed at. The record gains `counts.policies` when there is more than one policy; with one it is the
  one-car twin's byte for byte.
- **When it acts.** On the manual trip, on an alarm in ALARM in either documented shape, and on any event it
  cannot parse: it fails closed. That includes an event its own rules stop on: whatever error reading the
  event ends in, it is the trip, never an error before the first call. A cleanly parsed OK or
  INSUFFICIENT_DATA does nothing, and the manual status makes the read-backs only. The table is in the file's
  docstring, and a test holds every row. Both alarm fixtures are written from the documentation. The direct
  shape supplies `alarmData.state.value` and `alarmData.alarmName`, with no `Records` or `manual` field.
  The function logs its own record rather than retaining the event. The templates connect the breaker
  alarms directly to the function; nothing leads from the notice topic to the function.

- **Every step is attempted whatever happened to the others,** and the function raises at the end when
  anything failed. A missing environment value stops no step whose own inputs are there.
- **The read-backs give the verdict, not a call's error code.** What each call answers when its work is
  already done is not known, so a cut step counts as done when its read-back shows the cut, also when the
  service answered its write with an error. A write that was refused as not authorised, or that got no
  answer, is a failure whatever is read back: a function that may not write is no breaker. A cut whose
  read-back does not show it is a failure although every call was accepted, and so is a read-back that
  could not be made.
- **Its time is counted, for one address per endpoint name.** Each client has short time-outs and one attempt.
  That bounds no call by itself: the connect time-out is per address (the SDK tries every address an
  endpoint's name resolves to in turn, each with the whole time-out), and the read time-out is per read, not
  per reply. The file's docstring has the arithmetic: it holds for the largest set the function is counted for
  when each name resolves to one address. Against an endpoint that is silent on several addresses the runtime
  ends the function at its time-out before the later steps: those are not attempted, no log record of the end
  state is written, and the function's `Errors` metric is the sign that is left (with the notice topic, its
  alarm notifies the owner). How many addresses the two names resolve to is recorded by the function-status reading,
  and the function's time-out is the owner's to raise for it (the file, and the driver's create call and
  read-back). A trip makes 3C + K + P + 2 calls (C certificates, K client ids, P distinct policies): the one-car
  twin's 7 fit its 30 s; the largest set, three cars, makes 17, counted at 42 s, and two or three cars are given
  45 s; `twinctl status` fails when the function's time-out is under the count
  of its own lists. These are design values; nothing was measured.
- **What it returns and raises holds states and counts,** never a value of its environment, of the event
  or of the request: the payload lands in the driver's state directory and `trip --capture` copies it. Its
  log record, inside the account, names what was acted on, what invoked the function and the request.
  The deployed function is held to the zip it was made from. A source edit changes the zip and
  `status` reports the difference. Reapplying the function requires a rebuild and the owner's approval.
- **Two test tiers.** `tests/test_sdv_breaker.py` gives the function hand-written clients and runs in CI,
  where no SDK is installed. `tests/test_sdv_breaker_model.py` is opt-in: in one dev venv outside every
  work tree, installed from `breaker/requirements-dev.lock`, botocore's own clients stand in with a Stubber
  in front of each, offline, so that every call's argument names and types are held to that pin's service
  model. The pinned SDK is not the runtime's.

## Redaction (`redact.py`)

The account's replies name the account. The raw replies stay in the state directory. What leaves it, a line on
the terminal or a file of a capture, is redacted on the way out:

0. A terminal's colour codes are taken out, as the scanner takes them out before it looks.
1. **The literals first**, the longest first: the exact local values of the state directory's `literals.json`,
   each replaced by its kind in angle brackets (`<thing>`, `<account>`).
2. **A PEM block**, with its body. A block that is cut short takes the rest of the text with it.
3. **ARNs**, whole; then the data endpoint, its host whole (the labels in front of the one next to `iot`, and
   a `.cn` after `.com`, go with it), a registry host that starts with an account id, and `cert/` with the 64
   hex characters after it. The endpoint is found from where the run of letters, digits and hyphens in front
   of `.iot` begins, so a host glued to an option or to a diff's minus goes too; where the prefix went as a
   literal, what is left glued to `.iot` goes here (`<endpoint-prefix><endpoint>`).
4. **The scanner's other shapes**: an e-mail address, an IAM unique id, an EC2 host name, a resource id, a
   UUID, an address that is not the project's own.
5. **A standalone 12-digit run**, last.

The shapes are `scripts/aws/leakscan.py`'s own patterns, read from that file. After the last step the result is
given to the scanner, and what it would still flag is refused: the output is clean by the scanner, or there is
none. A `.json` file changes in its strings only, keys included, and every other byte stays; a number is never
rewritten. A `.jsonl` file gets that rule line by line. A copy into a capture directory is all or nothing: every
file is redacted before the first is written, a destination that holds something is refused, and when the file
system stops a copy part-way, what it had written is taken back.

**Encoded text is refused, never masked.** A block of 64 or more base64 characters (`undecoded data`), and
whatever is found only once a text's percent escapes are decoded, have no mask: no rule sees what such text
holds, and a mask in its place would call the copy clean. The text, the document or the whole copy is refused
by the finding's name, so that the reply is looked at and the field left out. A sha256, an image id, a path
with one in it and a PEM block's body are not taken for encoded data. A function's invoke with its log tail
carries such a field (`LogResult`); the driver never asks for it.

**What a refusal says.** Never where anything lies on this machine: not the state directory, not the source's
or the destination's place, and not the system's own message, which would name one (its reason alone is passed
on). A copy names the file it stops at by its place inside the source (`iot/reply.json`), which a copy that
succeeds would write into the capture anyway, and only once that name itself passed the redactor. A name the
redactor would change is not printed: that file is told as "file N of M".

**A sha256 is kept.** A certificate id is 64 hex characters, and so is a sha256, which a capture holds by the
hundred. Only `cert/` and 64 hex characters are a shape. A certificate id that stands alone, like an S3
canonical user id, goes only as a literal.

### The literals file

`<state directory>/literals.json`, written by hand or by the driver, never kept here:

```json
{"v": 1, "literals": {"thing": ["example-thing"], "account": ["123456789012"]}}
```

- A kind is a short lower-case label. Its values are exact strings of 3 characters or more.
- A value that is part of a mask the redactor writes (`arn`, `host`, `account`, a kind's own label) is refused
  when the file is read: in the output it could not be told from the mask. The kind can be given another
  label; a chosen name that one of the fixed masks spells cannot be a literal.
- The kinds the plan names: the chosen names, the endpoint's prefix, the certificate id, the account id, the
  owner's notice address, the canonical user id. A name that must never leave this machine goes here too.
- The file is read from the state directory and from nowhere inside a work tree: not this repository's tree,
  and not any other checkout (a `.git` above the file, found by walking up; git is never run).
- A state directory with no literals file is refused. It is not read as "no literals".
- No message prints a literal, a kind or the directory.
- **The region is no literal of the driver's.** The redactor does not treat a region as an identifier, so the
  one document that holds nothing else, the bucket's location (`apply bucket`, `teardown bucket`), prints the
  value of `TWIN_REGION`, and so does a hash of that document's bytes. An owner who keeps the region off the
  terminal and out of a capture adds a kind `region` with that value to `literals.json` by hand:
  `twinctl literals` keeps a kind that is not its own, every command then prints `<region>`, and a stop whose
  literals file is behind (another role or profile than the state's) still takes the kinds the file holds.
  Whether the region is kept so is the owner's to say before the first step in the account.

```
python sdv/cloud/redact.py --state <state directory> filter [--json]    stdin to stdout
python sdv/cloud/redact.py --state <state directory> copy SRC DST       a file or a directory
python sdv/cloud/redact.py --state <state directory> scan DIR           the scanner, with the literals
```

`--no-literals` in place of `--state` masks the shapes only. It has to be said; it is never the default.
**A capture is called clean only by a scan with the state's literals** (`redact.py --state ... scan`, which
gives them to the scanner; `leakscan.py DIR` by itself knows the shapes only): a file that holds names and no
shape (the file of the four calls by hand, a listing of names) is flagged by the literals alone, and a scan
without them passes it. Both scan commands list the first 50 findings and, when there are more, a count of
every shape, so that a finding of a kind a copy refuses (encoded data, a document that does not parse) is
seen although it lies past those 50.

## The image transport

Private image transport with a separate pull identity. **Nothing of it is there until its key is
given**: with `TWIN_ECR` unset or `0` and no `TWIN_PULL_ROLE`, every render, every hash, `status` and `exit-checks` are the ones the
twin stands on, the operator role's policy among them (`tests/test_sdv_cloud.py` holds each other step's
render to the baseline recorded without it). The keys (`.env.example` has them):

| key | what it adds |
|---|---|
| `TWIN_ECR=1` | the steps `ecr-repository` and `ecr-lifecycle`, the operator policy's ECR grants, `push`, and the exit's ECR rows. `TWIN_ECR=0` takes effect only once no ECR step stands: while one does, the steps that stand keep all four |
| `TWIN_PULL_ROLE` | the pull steps, the operator policy's grants on the alias and the pull role, `ecr-config`, the exit's pull rows; bound once a pull step is recorded and held while any pull step is on record: once `apply pull-role` has read the role, for good (twinctl never deletes it) |
| `TWIN_ORIN_CSR`, `TWIN_ORIN_CERTIFICATE_OUT` | the Orin's signing request (made on the board, where its key stays) and where the pull certificate's PEM is written |
| `TWIN_PULL_THING` | only if a certificate attached to no thing gets no credentials: the thing it is attached to; bound once `pull-thing` is recorded, while that step is on record |

A key that is bound (the pull role, the pull thing) refuses every command but `trip` under another value, or none, while its steps
are on record in any form but absent or deleted (`names-changed`, by the key's name and never by a value). For the pull role that
is for good once the owner's read of it is recorded, as for `TWIN_OPERATOR_ROLE`, and the way out is the twin's own: once nothing
stands, `twinctl literals` and then `twinctl baseline --again` take new names. The pull thing is free again once `pull-thing` is
torn down.

**The steps** come after every step of the twin's, so that a teardown removes them first, and a state that records one keeps it in
its table whatever the names file says, as row 19's.

- `ecr-repository`: one repository per app, `sdv-twin/<app>` (`sdv-twin/hard-brake-hazard` now), a constant namespace with no
  names-file value in it. Tags `IMMUTABLE`, encryption `AES256` given explicitly, the twin's tag, no scanning configuration, and
  never a repository policy (with none, only this account's principals reach it, through IAM). One that is there and not ours is
  refused. Its tag is made and not read back by the step, as no step of the twin reads its tag back: `verify-gone`'s tag query is
  where a tag is read, and the repositories' listing finds a leftover that carries none. Its teardown is refused while the
  repository holds an image (the delete takes no `--force`): emptying it is by hand,
  `aws ecr list-images --repository-name sdv-twin/<app>` and then `aws ecr batch-delete-image --repository-name sdv-twin/<app>
  --image-ids imageDigest=<digest>` for each, under the operator profile.
- `ecr-lifecycle`: one rule, priority 1, any tag status, the newest 10 images kept (a design value: v1-v3 of a few apps fit).
- `pull-role` (the owner's kind): the role the IoT credential provider assumes, trusted by `credentials.iot.amazonaws.com`
  alone, for this account and the role alias (the IoT developer guide's confused-deputy example for the credential provider). Its
  policy is `ecr:GetAuthorizationToken` on `*` and `ecr:BatchGetImage` and `ecr:GetDownloadUrlForLayer` on the twin's
  repositories, and nothing else: not the `ecr:BatchImportUpstreamImage` of AWS's pull-only managed policy (no pull-through cache).
- `role-alias`: `sdv-twin-ecr-pull`, the pull role, credentials of 3600 s.
- `pull-policy`: `<prefix>-ecr-pull`, `iot:AssumeRoleWithCertificate` on that alias and nothing else; no IoT data permission, so
  the pull certificate is outside the breaker by design.
- `pull-thing` (only with `TWIN_PULL_THING`), `pull-certificate` (from the Orin's request, INACTIVE), `pull-attachment`.
- `pull-active` and `pull-inactive`: actions that set the pull certificate ACTIVE for a board day and INACTIVE after it, each run
  by its own printed hash, every time.

**The operator role's policy** gains, only with `TWIN_ECR=1`, the reads with no resource type on `*` (the token, the
registry's description, policy, pull-through cache rules and scanning, the repositories' listing, and ECR Public's
`DescribeRepositories`), every repository action of the twin's (management, lifecycle, the repository policy's read, image listing
and deletion, push) on `repository/sdv-twin/*`, and a Deny that names ECR Public's write actions in place of `ecr-public:*`, so
that the exit can read that ECR Public holds nothing. Only with `TWIN_PULL_ROLE`, it gains the alias's create, describe and
delete on that alias, its listing on `*`, and `iam:GetRole`, `iam:GetRolePolicy` and `iam:PassRole` on the pull role alone. The
owner remakes the policy from the render only when a key is given. The Service Authorization Reference's pages for ECR, ECR
Public, IoT and IAM were read for the action list; the listing of every repository is on `*` because a listing names
no repository, so no repository's ARN can hold it. A narrower `repository/*` of the twin's region and account would need a
wildcard exception of its own; the driver permits `repository/sdv-twin/*` and nothing broader. Whether ECR answers
that listing to this policy is first seen at the repository step, under the remade policy (`exit-checks` and `verify-gone` read it).

**`status`** knows two certificate sets: the function's environment is held to the twin's data certificate alone, as before; an
ACTIVE certificate outside the data set and the pull certificate fails; the pull certificate ACTIVE is said ("active: a board
day") and is no failure. **`exit-checks`** adds, with `TWIN_ECR=1`, no repository policy on a `sdv-twin/` repository, no registry
policy, no replication rule and no pull-through cache rule (the registry's scan type as a shape), nothing in ECR Public (read
through `us-east-1`), and the repositories exactly the expected ones, `IMMUTABLE`, `AES256`; with `TWIN_PULL_ROLE`, the pull role,
the alias and the pull policy as rendered, and the pull certificate carrying the pull policy and no other.

**`twinctl push --app NAME --version X.Y.Z --arch arm64 --store-id ID --config-digest CFG [--docker PREFIX] [--approve push:HASH]`**
prints its render (the repository, the tag `<version>-<arch>`, the store ID, the config digest, docker's prefix, the CLI's two
calls) and its hash, and is refused without the approval, or while `ecr-repository` is not recorded as made and proven. Then the
config digest is proved from a `docker save` stream (an index is refused, and the config must be `linux/<arch>`) before anything
is tagged; the store ID is tagged; `aws ecr get-login-password` is piped into `docker --config <a temporary directory> login
--password-stdin`, so that the password is on no argv, in no reply file and in no file but that directory's, which is removed with
the tag whatever happened; the image is pushed; `describe-images` by the tag must give the store ID as `imageDigest`. The push
is on record before it is sent (sending), and stays there however it ended, as a create of the driver does: `pushed` with the
manifest digest once the read-back gives the store ID, `unverified` when the read-back fails or gives another digest, and still
`sending` when docker's push ended in an error; the last two may have put the image, and `status` lists each push that is not
`pushed`. The state's `pushes` holds each tag's latest push (its store ID, config digest and status). Docker's words are never
printed: they name the registry, which holds the account. For WSL's docker the prefix is `wsl.exe -d Ubuntu-24.04 -- docker`, and
the temporary directory is given to it as `/mnt/<drive>/...`. The local tag goes by `docker rmi <the registry's reference>`,
which removes an image whose only name that is. An image with no other name than the registry's reference is refused before
anything is tagged (push-image-unnamed), so that the rmi only ever untags: `docker image inspect` reads its names, and a build or
load of its own name comes first. A push refused by the proof of the image, or for its want of a name, tagged nothing and spends no
approval: its printing still stands for the retry, and the approval is spent when the tag is made.

**`twinctl ecr-config --out FILE`** writes the pulling host's one root-only file: `credential_endpoint` (from
`describe-endpoint --endpoint-type iot:CredentialProvider`), `role_alias`, `region` and `registry`, as JSON, outside every work
tree, mode 0600, and prints nothing of its content. It is refused until `role-alias` is recorded as made and proven. The file goes
to the host, root-only; it is the updater's `--registry-file` and `ecrlogin.py`'s `--config`.

**`ecrlogin.py login --config FILE --device DIR [--docker-config DIR] [--docker PREFIX]`** (the standard library only, for the
board's own Python) fetches the role alias's credentials over mutual TLS with the device directory's `device.crt` and `device.key`
(the connector's file names), the server held to its `ca.pem` and named by SNI; signs one SigV4 call of ECR's
`GetAuthorizationToken` with them, the session token signed as `x-amz-security-token`; refuses a token whose proxy endpoint is not
the file's registry; and logs docker in by stdin under `--docker-config` (default `/run/sdv-local/ota/docker`, the updater's,
which must be mode 0700). It prints one line, the token's expiry, and no host, key id, token or path. `ecrlogin.py logout
[--docker-config DIR]` runs docker's logout for each registry docker's file names and removes the file whatever docker answered: a
logout that docker refused is said (exit 1), and the file with the token is gone all the same. Its signature is held to
botocore 1.43.111's for the same request (`tests/test_sdv_ecrlogin.py`).

**The redactor and the scanner** needed no new shape: the credential provider's host
(`<prefix>.credentials.iot.<region>.amazonaws.com`) is a form of the endpoint's shape and goes whole, and a role alias's ARN is an
ARN and goes whole as one. Tests hold both in the forms the pull side meets them.

What these unit tests do **not** demonstrate: the account configuration or a deployment; that the credential provider gives credentials to a certificate attached to no thing,
or the exchange end to end (the pull certificate's step and the PC rehearsal); that ECR answers a listing of every repository to this policy; which
service name `CreateRoleAlias` passes the pull role to (the statement names the one role and no service); that a push from
Docker's containerd store keeps the manifest's bytes (the read-back settles it); that `aws ecr get-login-password` takes no
skeleton (`plan` takes it so, from memory); anything on the Orin or on a1.metal; secure OTA (no image signing, no root of trust: a
token and a key on a host are files); or any timing.

## The release repositories

Two more repositories beside the app's, under
the same key. With `TWIN_ECR` unset or `0` nothing of it is there, and every render, hash, `status` and `plan` output is the one
before it: also while the app's `ecr-repository` and `ecr-lifecycle` stand (which keep the app's steps and grants under any key),
as long as neither OTA step does.

- `ota-repositories`: `sdv-twin/releases`, where each release statement travels as a tiny image that runs nothing,
  and `sdv-twin/pi5-payload`, for the Pi 5's payload. Each is made as `ecr-repository` makes the app's: tags
  `IMMUTABLE`, encryption `AES256` given explicitly, the twin's tag, no scanning configuration, never a repository policy; one
  that is there and not ours is refused, and the teardown is refused while one holds an image.
- `ota-lifecycle`: the same one rule on each, the newest 10 images kept.

They are steps of their own, right after `ecr-lifecycle` and before the pull steps (a teardown removes them before the app's
repository), so that `ecr-repository` and `ecr-lifecycle` keep the renders they were made from. `TWIN_ECR=0` takes effect only
once no ECR or OTA step stands; the two OTA steps, `plan`'s reads of their repositories and their place in the exit's set come
with `TWIN_ECR=1` or a standing OTA step, never with the app's steps alone. On a twin whose app steps stand, setting `TWIN_ECR=1`
therefore makes the exit's repository row FAIL (expected 3, listed 1) until `ota-repositories` and `ota-lifecycle` are applied. The first create is the owner's, by its own yes, as for every new kind.
**The operator role's policy does not move**: its repository statement is on `repository/sdv-twin/*`, which holds both, and so
is the pull role's; the tests hold the render to the one without these steps. Their tag is the twin's, which is exactly what the budget's
one tag filter selects, so their storage is counted under it (ECR is outside the breaker). `exit-checks` expects the app's
repository and these two, each `IMMUTABLE` and `AES256`. `pi5-payload` has no push here: the payload joins a release only once its
cloud gate exists.

**`twinctl push --statement FILE --store-id ID [--docker PREFIX] [--approve push:HASH]`** pushes a release statement's image into
`sdv-twin/releases` under the tag its own sequence gives: `rel-NNNN`, in at least four digits (`rel-0007`), read from the
statement and never typed. A test statement takes `test-NNNN`: `sign_release.py` keeps one ledger per key and kind, so a release's and a test
statement's sequences may meet. **Each tag is used once and never moved**, and there are no MUTABLE tags: a rollback is a newer
statement naming the older image, under the next tag. FILE is the statement as `sign_release.py` wrote it (canonical, the format
`sdv-ota-release/1`, a sequence from 1 to 2^53-1, `test` true or absent, arch arm64), and the `statement.sig` it wrote beside FILE
in the same directory is read with it (64 bytes). The signature **is held byte for byte to the statement.sig beside the file** and
never verified: that is the board's. It takes none of `--app`, `--version`, `--arch` and `--config-digest` (push-form). It
prints the repository, the tag, the kind, the sequence, the app, the image_id, the statement's and the signature's sha256, the
store ID and docker's prefix, and is approved like an app's push; the render's hash covers both sha256s. It is refused before that
when the state records the tag `pushed`, or records under it another statement, signature or store ID (statement-tag-used), and
while `ota-repositories` is not recorded as made and proven. **A push that never ended is taken up again**: one of the same
statement, signature and image on record as `sending` or `unverified` (its `docker push` or its read-back failed) is printed again,
with a line saying so, and the registry's read under the new approval decides: the tag absent, it is sent; the store ID itself
under the tag, the record is set `pushed` and nothing is sent; another image under it, statement-tag-taken. Nothing is moved by
that: the registry never held the tag, or holds the very image. Under the approval it reads the tag in the repository first and is
refused when it stands there (statement-tag-taken; nothing tagged, the approval not spent). The image is then proved from its
`docker save` stream before anything is tagged: one platform's manifest, `linux/arm64`, no `Entrypoint` and no `Cmd`
(statement-image-runnable), and 1 to 4 layers holding, at a layer's root, one `statement.json` equal in bytes to FILE and one
`statement.sig` equal in bytes to the one beside FILE (statement-differs; a signature not of 64 bytes is statement-image-unreadable),
as ota-lite reads them. **Nothing else may lie in the image** but a layer root's own directory entry: a key, a ledger or a docker
configuration in the build directory would otherwise go into ECR (statement-image-unreadable; the stray name is not printed). From
the tag on it is an app's push; the state's record adds the statement's and the signature's sha256. Beside that record, under the
same key, the state's `statements` holds the statement's image_id, kind, sequence and sha256, written once the image is
proved, before the tag, and again when a push is taken up again: it is what `select` reads. The push's record keeps its
own fields: a statement is pushed when `pushes[key]` is `pushed` and `statements[key]`'s statement sha256 is `pushes[key]`'s, and its
image_id, kind and sequence are read from `statements`, never from the push's record.

**The step before it is `sign_release.py image`**: the statement is signed on Windows (`sign_release.py sign`, its key and
ledger outside every work tree), and its image is built in WSL Ubuntu-24.04's Docker from the two signed files alone:

```
python3 sdv/ota/sign_release.py image --statement FILE --out-dir DIR [--docker PREFIX]
```

It reads FILE and the `statement.sig` beside it (64 bytes), refuses a DIR inside a git work tree, inside the repo, not empty or
absent, copies exactly the two files into DIR with a two-line build file (`FROM scratch`, one `COPY` of the two to `/`: no
`ENTRYPOINT`, no `CMD`, no label, no `RUN`), and runs `docker build --platform linux/arm64 --no-cache --provenance=false
--sbom=false -q -t sdv-statement:<rel|test>-<NNNN> DIR`. The local name is the one `push --statement` needs (push-image-unnamed
otherwise), its tag the one the push gives in `sdv-twin/releases`. It prints the image ID docker printed, given to the push as `--store-id`,
the local name and the statement's and the signature's sha256, and touches no key and no ledger. It does not repeat the push's
proof: the push proves the image before anything leaves the PC.

The lifecycle rule keeps the newest 10 images of `sdv-twin/releases` whatever their tag, so **test and release statements share
the 10**: ten test statements pushed after a release statement expire it, though the board may not have taken it yet. Push the
release statement the board is to take next after the day's test statements, or check it with the repository's image listing
before the board takes it. A rule per tag prefix (`rel-`, `test-`) would be the owner's change, not this one. An expired statement's
tag stays used: the state's record still holds it.

What this does **not** demonstrate: the account; that the board finds a statement under `rel-NNNN` (ota-lite looks it up by
sequence, `sdv-twin/releases:rel-NNNN` or a test statement's `test-NNNN`, NNNN its kind's spent sequence + 1, and
`sdv/ota`'s tests hold that, not the account); that WSL's Docker stores the image `sign_release.py image` builds as one platform
with no attestation (the first real push proves it); that a statement verifies; or what the lifecycle rule and the tag filter do
in the account.

## The fleet: cars B and C beside the twin

The twin's account side for a set of up to three cars. Car A is the twin's own thing, certificate and
policy, unchanged; cars B and C are 2 and 3 (`sdv/stack/fleet.py`'s instances). **Nothing of it is there until its key
is given**: with neither `TWIN_FLEET_THING_2` nor `TWIN_FLEET_THING_3`, every render and every output is the twin's own
(`tests/test_sdv_cloud.py`'s pins hold them; only the function's pins moved, with the breaker's source). The keys
(`.env.example` has them):

| key | what |
|---|---|
| `TWIN_FLEET_THING_2`, `TWIN_FLEET_THING_3` | car k's thing and MQTT client id, in `TWIN_THING`'s form, beginning with `TWIN_PREFIX`; refused by the key, never by the value, when `_3` is given without `_2` or a thing is the twin's, the pull thing's, the other car's or the rehearsal's (`<prefix>rh-thing`); bound once the first of the car's steps is recorded, and held while any is on record |
| `TWIN_FLEET_CSR_k`, `TWIN_FLEET_CERTIFICATE_OUT_k` | car k's signing request (made where its key is made and stays: in WSL for a PC car, on the board for a board's) and where its PEM is written (`device.crt` in its device directory) |

No key names a policy: car k's is `<prefix>-device-<k>`. `trip` is held to none of these keys: a fleet key whose value
has not its form, a fault between them, or another thing than the state's binding is said, and the stop goes on (a
key twinctl does not know refuses every command, the stop's among them, as for every key).

**The steps**, after every step of the twin's and the image transport's, car 2's before car 3's, so that a teardown removes them
first (car 3's, then car 2's, each car's attachments, policy, certificate, shadows, thing): `fleet-thing-k`;
`fleet-shadows-k` (no create call; approved with `fleet-active-k`, and deleted before the thing by
`teardown fleet-shadows-k`); `fleet-certificate-k` (INACTIVE, held to the certificates' listing before its create,
`recover fleet-certificate-k` as `recover certificate`); `fleet-policy-k` (the device policy with car k's thing,
held to `topics.py`'s topics for it); `fleet-attachments-k` (the policy to the certificate, the certificate to the
thing `EXCLUSIVE_THING`); and the actions `fleet-active-k` and `fleet-inactive-k`, each run by its own printed hash.
A state that records a car's step keeps the car in the table whatever the names file says. While a fleet step stands,
no pull, ECR or twin step can be torn down before it (the table's order).

**The breaker's set** is car A and every car whose `fleet-attachments-k` stands: a certificate carries traffic only
when ACTIVE with its policy attached, so the attachment is the boundary, and a car can leave the set before its
certificate is deleted. The set takes the function's environment (the certificates, the client ids, and one policy
per certificate in their order: the breaker's pairs), its time-out (30 s for car A alone, 45 s for two or three
cars), the breaker role's statements `Certificate`, `Connection` and `PolicyTargets` (a list for two or three cars, a
string for one, as before), `reattach-policy` (one attach for each set car after the twin's), `restore` and the stop's
file. **A car joining or leaving** the set takes back every record that stood on it: the breaker role's `verified`,
`function-status`, the dry trip, every alarm test, `reattach-policy` and every `fleet-active-j`. Only the highest car
whose steps stand can leave. A set change is refused, each by its name and before any write, while a fleet
certificate reads ACTIVE (`fleet-active-standing`; `fleet-inactive-k` is the way out), while a code update is due
(`code-first`, except the change back to the set the function names, a leave after which the function names a part of
the set, and a teardown on a twin read as cut), and while the function's update is not settled (`still-updating`).
With both cars joined before `update-config` and a code update then due, the way to `update-code` is car C's leaving
and its other teardowns, then car B's leaving (the change back); the cars join again after the code.

**`twinctl update-config function`** is the sibling of `update-code` for the set: it replaces the function's time-out
and environment in place with their render for the set and changes nothing else (`lambda
update-function-configuration`, the CLI's wait, the read-back), printed and run by its own approval
(`--approve function-config:HASH`). It refuses, each by its name and before any write: the function not recorded as
made, or not found; a code update due (`code-first`: the code goes first, on the environment the function stands
on); a car of the set whose attachments are not made and proven; any difference of the function from its render but
those two (`function-differs`, printed); the two already the render's (`nothing-to-update`); a fleet certificate that
reads ACTIVE (`fleet-active-standing`); a breaker role that, as read, does not allow every certificate, client and
policy of the set (`breaker-role-short`: the role is read, not its record, so a car's leaving runs it on the wider role
and the owner narrows the role after); a caller that is not the operator role. The update is on record before it is
sent, with the sha256 of the time-out and the variables as read and as rendered (never the values, which name the
account and the things), and never retried. `status`, `update-code` and `update-config` each settle the function's
`updating` record by its kind: a code record as `update-code` does; a configuration record by the two fields as read
against the recorded hashes (`InProgress` refused; the update's `to`, updated, and `function-status` and the dry trip
run again with what stood on the function; its `from`, not updated; neither, `update-unsettled`, read by hand;
`Failed` adds a word and overrides nothing). The operator role's policy holds `lambda:UpdateFunctionConfiguration`
on the function only while a fleet car's steps are in the table or such an update is on record; `plan` then gives its
calls to the CLI and holds the policy to them.

**`fleet-active-k`** stands on its car's attachments and `reattach-policy`, and its checks are read before its call,
each refused by its own name with nothing sent: every breaker alarm there, not in ALARM, with its actions enabled; car
k's policy attached to its certificate and the certificate to its thing, exclusively; the function as read its render
for the set (environment, time-out, the recorded code) with no code update due and no update unsettled; the breaker
role as read its render; `function-status`'s last run `done`; the dry trip's last run `done`, and its record a cut
with `counts.certificates`, `counts.client_ids` and `counts.policies` each the set's size. So no fleet certificate is ACTIVE unless the function's
environment, its role and a dry trip cover it. `fleet-inactive-k` needs the certificate alone and is refused by none
of these.

**`status`** gives each fleet certificate's state, its policy and its thing; fails unless the function's
certificates, client ids and policies are exactly the set's, the policies paired with the certificates by position;
fails when the function's time-out is under the count of its own lists; and fails on a set car's certificate that is
ACTIVE unless the breaker's proof for it stands (its `fleet-active-k`, `function-status`, the dry trip, every alarm
test and `reattach-policy` all `done`, every breaker alarm armed, the breaker role as rendered, both assertions ok):
"active: a fleet session". In a trip's own `status`, its proof, a set car's certificate that is still ACTIVE fails
whatever the records say: the cut did not reach it. An alarm's own run that did not cut is seen while its alarm reads
ALARM, and not once it reads OK again.
Between a car joining and `update-config` the function names fewer certificates than the set, and the first assertion
fails: that window is expected, and no fleet certificate is ACTIVE in it. With no fleet key the new checks print only
on a failure.

**`restore`** gives the twin's three calls and, with a fleet car's certificate on record, one call for each fleet car of
the set (its policy attached again). It never makes a fleet certificate ACTIVE: after a restore each
`fleet-active-k` runs again by its own approval and checks. The stop's file holds
the four calls and, with a fleet car's certificate on record, three calls for each fleet car. A fleet car's
policy or certificate that the function's environment names is not torn down (`fleet-still-covered`) unless the twin
is read as cut (the rule disabled and every certificate the environment names INACTIVE, each read); `restore` and
go-live's checks are refused while the environment names what is not found (`fleet-named-gone`). So the whole
teardown, the last resort, needs no IAM change and no `update-config`: `twinctl trip` first, then the fleet's steps in
reverse.

**The thresholds stay derived for one thing** (`DECIDED_THINGS` stays 1). The
fleet's normal traffic stays under every threshold by design values, but derive.py's checks for the limiter's worst
case and for restarts do not hold for three connectors: a fleet that misbehaves trips the breaker, which is the safe
direction, and the bound on a leak stands. Things, certificates, policies and named shadows have no monthly price in
the cost model.

What these tests (`tests/test_sdv_cloud_fleet.py`, `tests/test_sdv_breaker.py`) do **not** demonstrate: anything in
the account (IAM's reading of either role, of a list in the breaker role or of a role wider than its render, IoT's
three exclusive attachments and three policies); what the service answers to `update-function-configuration` or its
wait, or reports while an update is in progress or after one fails; that the breaker's counted time holds in the
runtime; the fleet's traffic, or whether the shadow alarm trips under it; any cost or any timing.

## The twin-only budget

**Nothing of it is there until its key is given**: without `TWIN_BUDGET`, or with `TWIN_BUDGET=0`, every render, every
hash, the table's order, `plan` and the operator role's inline policy are as before (`tests/test_sdv_cloud_budget.py`
holds them to `tests/test_sdv_cloud.py`'s pins). `TWIN_BUDGET=1` adds two steps right after the operator role's, both
the owner's to make by hand from their render, and the command `spend`. The key is bound once one of the two is
recorded, and the stop is not held to it.

| step | what |
|---|---|
| `operator-budget-policy` | The operator role's managed policy, `<TWIN_OPERATOR_ROLE>-budget-read`, reads only: `budgets:ViewBudget` on the twin's budget, `iam:ListAttachedRolePolicies` on the operator role, `iam:GetPolicy` and `iam:GetPolicyVersion` on itself, `ce:GetCostAndUsage` on `*`. The owner makes it from the render and attaches it to the operator role; `apply` reads it and records `verified` only when its document is the render and the role's attached managed policies are this one alone (another is named by its count). Its own reads denied mean that it is not attached (or that its document does not grant them), and say so. The inline policy does not move. |
| `budget` | The monthly cost budget `<TWIN_PREFIX>-twin`: US$10, unblended, credits and refunds left out, one filter on the twin's cost-allocation tag, three actual alerts, at a half, four fifths and the whole of the limit (`BUDGET_ALERTS`), by e-mail to `TWIN_NOTICE_ADDRESS`, no forecast alert. Held by its hash: `apply budget` prints the render and its hash and writes `<state>/budget-by-hand.txt`, the owner's one CLI line (its content never printed), and reads nothing; the owner runs that line under the owner's own identity; `apply budget --approve budget:HASH` then reads the budget back as the operator role (one printing, one run) and records `verified` with the approved hash only when every field reads as rendered, each field that differs named by its field and never by its value. No call of twinctl writes to Budgets. |

`plan` holds every new read to the inline and the managed policy as one set, and gives the owner's line to the CLI too,
held to neither. `status` says each step as `read, as rendered`, `differs (<fields>)`, `not found` or `not read (denied)`,
never an amount, and reads neither in a trip's proof. `teardown` deletes neither, and names both as the owner's to remove
by hand, the budget first; `verify-gone` reads each by name (the budget also once its render was printed, before any
approval) and records each deleted once it is read as gone, the policy only after the budget.
Every Budgets and Cost Explorer call carries `--region us-east-1`, and every Budgets call `--account-id`. The forms are
the AWS CLI's own service models' and examples' (2.35.1), read offline; what they do not settle is from memory.

What these tests do **not** demonstrate: anything of the account (what Budgets, IAM and Cost Explorer answer, whether
the tag catches the twin's whole cost: a charge AWS does not attribute to a tagged resource is outside it), the bill,
the spend as it happens (Budgets follows billing data at least once a day), or that the cap is held: a budget alerts,
and cuts nothing.

## The cockpit keys in `config`

The cockpit's settings ride the `config` shadow the connector already reads and reports: no new topic, no change to the device policy's grants, no IAM change.

- **The device policy's size.** Every render of a device policy, the twin's and each fleet car's, is held to AWS's IoT
  policy quota: at most `IOT_POLICY_MAX_CHARS` (2048) characters without white space, else
  `document-refused:<id>`. The count is the compact JSON's: white space inside a string would be counted (the device
  policy holds none). No length is printed.
- **S11 in `exit-checks`.** The keys of `config` reported other than the rate, the paths and the status record's three
  must be among the twelve cockpit keys and `cockpit_link`, for the twin and each fleet car
  (`config_keys_outside_the_cockpit`, a count; no key is printed). It also admits `cockpit_last`, the reasons the
  car's connector reports when it clears an operator's write: an object (an empty one too) whose keys are among the
  eight settable keys and whose values are among the six reasons (`superseded_local`, `not_allowed`, `out_of_range`,
  `expired`, `apply_failed`, `busy_scenario`; twinctl's own copy, `COCKPIT_REASONS`, held to the agent's words by a
  test). Each other entry counts one into the same counter, and a `cockpit_last` that is no object counts one.
- **`cockpit-desired`** writes one cockpit key into `config` desired:

  ```
  twinctl cockpit-desired --key KEY (--value V | --clear) [--car K] [--approve cockpit-desired:HASH]
  ```

  The key and the value are checked against `sdv/aaos/cockpit_table.py` before anything is printed:
  `cockpit-key-unknown`, `cockpit-key-is-config` (rate_hz, paths, image_id, scenario), `cockpit-not-settable` (the
  speed display units, the rear areas), `cockpit-value-refused` (an enum is a decimal or 0x code of its configArray, a
  bool `true` or `false`, a temperature a decimal on the grid, never rounded). It is refused under `--rehearsal`
  (`cockpit-desired-rehearsal`: the rehearsal's thing has no `config` shadow) and when the thing's step is not on record
  as made, `thing` or `fleet-thing-K` (`cockpit-needs-thing`); go-live need not be. Then it prints, like a push, the thing,
  a line saying that a first write makes the `config` shadow (deleted by the teardown of `shadows` or `fleet-shadows-K`),
  the payload `{"state":{"desired":{KEY:value}}}` (null with `--clear`), the one `iot-data update-thing-shadow
  --shadow-name config` call and its render hash. With `--approve` it reads the operator role's identity, records the
  write in the state (`cockpit_desired`: key, value, car, time, status), sends it and prints the reply through the
  redactor. One printing, one write; one key per call. `cockpit_last` is no key of the table:
  `cockpit-key-unknown`.
- **What the connector clears.** With its downlink switch on, once the car's cockpit agent decided a write, the
  connector's next `config` report nulls that key in desired and writes the agent's reason in reported
  `cockpit_last.KEY`, or null after an apply (which deletes an earlier reason); a `dry` decision is never cleared, so
  a value `dry` recorded is written again after the switch goes to `apply`. The clear checks the shadow's desired stamp
  as the connector last read it, not the write in flight: an operator's write that reaches the shadow just before the
  clear may be deleted by it (the value lost in the cloud, never a wrong value in the car); write it again.

Not shown here: the connector taking the key (`sdv/connector`, its own tests), the cockpit agent or the Pi 5 setting it
(not part of these tests), or any of it on the account. What the clear leans on is unverified on the account: the service
merging a nested `cockpit_last` key by key with null removing a member (it may remove the attribute when its last
member goes, which S11 admits either way), a device's update allowed to null a desired key, and no delta for a key
removed from desired. The reasons are not on the twin's page.

## Select: the image a car installs

`select` writes the one `config` key `cockpit-desired` never writes, `image_id`, beside it and in its form:

```
twinctl select --image-id sha256:<64 hex> [--car K] [--approve select:HASH]
```

- Refused before anything is read or printed: an ID not `sha256:` and 64 lower-case hex digits (`select-id-form`), and under
  `--rehearsal` (`select-rehearsal`: the rehearsal's thing has no `config` shadow).
- Refused before anything is printed: a car the names file gives no thing (`select-car-unknown`), the thing's step not on record
  as made, `thing` or `fleet-thing-K` (`select-needs-thing`), and **an ID no pushed statement names** (`select-unsigned`): only a push into `sdv-twin/releases` the state records `pushed`, whose `statements` note (above, the
  statement push) holds that image_id and the record's own statement sha256, names it. A push on record as `sending` or `unverified`, one
  recorded with no such note, and the statement image's own digests never match: the board would refuse such an
  image at the statement anyway.
- Then it prints, like `cockpit-desired`, the thing, the image_id, each statement record naming it (its key, kind and
  sequence), the payload `{"state":{"desired":{"image_id":ID}}}`, image_id and no other key of `config` (`scenario` and the rest
  stay the connector's and the stack's), the one `iot-data update-thing-shadow --shadow-name config` call and its render hash,
  which covers the ID, the car and the statement records it stands on.
- With `--approve` it reads the operator role's identity and the breaker's alarms: one missing, in ALARM or with its actions
  disabled refuses the write (`select-breaker-not-armed`; the approval is not spent). It then records the write in the state
  (`select`: image_id, car, time, status) before it is sent, sends it and prints the reply through the redactor; a write the
  service refused is recorded `failed` (`select-failed`). One printing, one write.
- There is no `--clear`: a release is withdrawn by a newer statement.
- When a pushed statement of the same kind with a higher sequence names another image, the printing says so: ota-lite looks a
  statement up at its kind's spent sequence + 1 only, so a board past this statement's sequence takes the image only by a newer
  statement naming it.

Not shown here: the account (no write is made by the tests), that the connector takes the selection on the Orin, that the board
verifies the statement, or any timing. select stands on the state's record of the push, not on the registry: a statement the
lifecycle rule expired, or a repository torn down since, still reads as pushed.

## What it is not

- **Not the device side.** The connector, its locks and its probes are `sdv/connector`.
- **Not `scripts/twin/`.** That directory is the old same-image comparison tooling, kept under its name; a
  second directory called "twin" would invite a wrong edit, so the account side lives here.
- **Not `scripts/aws/`.** That is the bare-metal session tooling (self-terminating instances). The twin's
  resources are always-on and are created one by one, each approved by the owner. The leak scanner lives
  there and is shared: its twin shapes apply to a bare-metal session's capture too.
- **Not a store of identifiers.** Chosen names, ARNs, the endpoint, the certificate id, thresholds, approvals,
  raw replies, renders and the literals file live in a state directory outside every repo. Files here hold
  placeholders and documentation values only: `123456789012`, `example-thing`, `example_rule`, RFC 5737
  addresses, the endpoint `aexample000000-ats.iot.us-east-1.amazonaws.com`, a certificate id that is the hex
  digits in order. `tests/test_no_real_identifiers.py` holds this directory to its allowlist.
- **Not a proof that nothing leaks.** The redactor and the scanner know shapes and the literals they are
  given. A name that is not in the literals file passes both. So does one written in another case, split
  across a line, or in an encoding the scanner does not read: a base64 block under 64 characters, the
  URL-safe alphabet, hex, text encoded twice. A literal is taken out wherever its characters stand, so a
  chosen name that is a common word, or a short one, also cuts into records that only happen to hold it;
  which values may be literals is the driver's to settle.
  A JSON number is kept even when it equals a literal. A secret access key and a session token have no
  shape, and an IAM unique id is known by four prefixes only (a group's, a policy's or an instance profile's
  begins otherwise): a reply that holds one passes both unless the value is a literal, so which replies are
  ever copied is the driver's to settle.
- **Not an account verification record.** Files here hold templates and documentation values. Live
  configuration, credentials and run records stay outside every work tree. Unit tests use a CLI stand-in;
  its reply shapes, error codes, action names and resource forms do not establish the service's behaviour.
- **Not a proof that a call is authorised,** that a name is free, that a role is accepted at once, or of
  what a call costs. A policy can be read, not proven minimal.
- **Not an account-side breaker test.** The unit tests use fakes and a pinned service model:
  IAM's reading of its role, whether an alarm reaches it, the event's real shape, what each call answers
  when its work is already done, and which SDK its runtime holds are first seen in the account, before
  anything is live. Its log is read by hand: the driver has no read of it. Nor is it known whether the
  policy's targets still list a certificate for a while after an accepted detach: the function judges the
  detach by that listing at once, so a first trip would then raise although the cut is under way. The first
  dry trip's record is read for it, and the verdict on the detach is decided then. Nor how many addresses
  the function's two endpoint names resolve to, on which its counted time rests: `apply function-status`
  names the reading that records it.
- **Not a cost or timing record.** A figure in this directory is a design value and is labelled as one.
- **Not a fleet platform, not production-grade update delivery, not real time, not certified.**
