Invented corpus and question set for bench/recall.py. Nothing here comes from real notes.
Sections: "#FILE <path>" starts a memory file (relative to memory/), "@filler N" expands to N routine paragraphs,
"#QUESTIONS" starts "group | session lane | question | wants". A want is a card id or file path; "!ref" must never be returned.
#FILE global/feedback_commits.md
---
description: how to write commit messages
metadata:
  type: feedback
---
Commit messages are one short imperative line, 1 to 3 lines at most, and never name the assistant that helped.
#FILE global/feedback_testing.md
---
description: testing rules
metadata:
  type: feedback
---

## Never mock the database in integration tests
id: m-globnomock | date: 2026-02-11
Mocked tables hid a broken migration last quarter, so integration tests hit a real throwaway Postgres.

## Quarantine flaky tests the same day they flake
id: m-globflaky | date: 2026-04-02
A flaky test gets a ticket and a quarantine marker within one day, never a silent retry loop.
#FILE global/user_profile.md
---
description: who the user is
metadata:
  type: user
---
The user is a backend engineer who prefers Python over Go, dislikes ORMs, and reads logs in the terminal rather than dashboards.
#FILE global/feedback_reviews.md
---
description: review etiquette
metadata:
  type: feedback
---

## Review comments lead with the blocking issue
id: m-globreview | date: 2026-03-20
Put the one thing that blocks the merge first, then the nits, and label nits as nits.
#FILE global/feedback_deploys.md
---
description: deploy rules
metadata:
  type: feedback
---

## Deploys freeze on Fridays after 14:00 local time
id: m-globfreeze | date: 2026-01-30
Nothing ships to production on Friday afternoon; hotfixes need the on-call lead to approve.
#FILE global/feedback_format.md
---
description: formatter settings
metadata:
  type: feedback
---

## Black line length is 100 columns
id: m-globblack1 | date: 2026-01-15
All Python projects format with black at 100 columns.

## Black line length is 120 columns
id: m-globblack2 | date: 2026-08-03 | supersedes: m-globblack1
Wider screens won: every Python project formats with black at 120 columns now.
#FILE global/reference_editor.md
---
description: editor setup
metadata:
  type: reference
---
Editor setup: Neovim with the lazy plugin manager, theme tokyonight, leader key is space, relative line numbers on.
#FILE global/feedback_secrets.md
---
description: secrets handling
metadata:
  type: feedback
---

## Never paste credentials into the chat
id: m-globsecrets | date: 2026-05-09
Tokens and passwords go through the keyring helper; transcripts are kept for months.
#FILE repos/acme/rocket/telemetry.md
---
description: telemetry stream
metadata:
  type: project
---

## Telemetry stream samples at 100 Hz
id: m-rkttel1 | date: 2026-01-20
First flight computer build, serial link limited to 100 Hz.

## Telemetry stream samples at 200 Hz
id: m-rkttel2 | date: 2026-03-02 | supersedes: m-rkttel1
Serial link replaced by CAN, sampling doubled to 200 Hz.

## Telemetry stream samples at 500 Hz after the ADC swap
id: m-rkttel3 | date: 2026-06-10 | supersedes: m-rkttel2
New 24 bit ADC on the stand board; the stream now runs at 500 Hz.

## Telemetry dashboard shows jitter graphs
id: m-rktdash | date: 2026-04-11
The dashboard plots inter-sample jitter per channel; review pending.
#FILE repos/acme/rocket/thrust.md
---
description: thrust measurement notes
metadata:
  type: project
---
@filler 12

The thrust calibration constant is 1.0472 N per count, measured against the 50 kg reference weight.

@filler 12
#FILE repos/acme/rocket/igniter.md
---
description: igniter work
metadata:
  type: project
---

## Igniter timing refactor status and progress: design phase, current plan version documented
id: m-rktign1 | date: 2026-09-14
Igniter timing refactor current status report: design phase only, igniter timing progress tracking starts, latest plan version 1.

## Igniter timing refactor: sequencer rewritten, tests still red
id: m-rktign2 | date: 2026-10-30
The new sequencer compiles; eight timing tests fail.

## Igniter timing refactor is half done, valve driver pending
id: m-rktign3 | date: 2026-11-20
Sequencer tests are green; the valve driver port is the remaining half.
#FILE repos/acme/rocket/status_log.md
---
description: stand test log
metadata:
  type: project
---
2026-11-02 stand test 14 passed, chamber pressure steady.
2026-11-16 stand test 15 aborted at T-3, cause unknown.
2026-11-30 stand test 16 passed after the harness was reseated.
#FILE repos/acme/rocket/releases.md
---
description: releases
metadata:
  type: project
---

## Release 0.4 shipped with full release notes and version tags
id: m-rktrel1 | date: 2026-05-20
Version 0.4 released, release notes published, tags pushed.

## Release 0.5 released: version 0.5 release notes, version tags, release status
id: m-rktrel2 | date: 2026-09-01
Version 0.5 released with the new release status page and tags.

## Release 0.6 is in QA
id: m-rktrel3 | date: 2026-11-25
Version 0.6 candidate is with QA.
#FILE repos/acme/rocket/gimbal.md
---
description: gimbal notes
metadata:
  type: project
---

## Nozzle gimbal servo overheats above 70 C
id: m-rktgimbal | date: 2026-07-08
Add a 30 percent duty limit; the servo shuts itself down after four minutes of sweeps.
#FILE repos/acme/rocket/purge.md
---
description: purge system quirks
metadata:
  type: project
---
Purge valve V7 sticks when the nitrogen line is below 4 bar.
#FILE repos/acme/rocket/ci.md
---
description: continuous integration
metadata:
  type: reference
---

## CI runs on the self-hosted runner stand-ci-2
id: m-rktci | date: 2026-05-02
The runner sits next to the stand and has the hardware-in-the-loop rig attached.
#FILE repos/acme/rocket/feedback_units.md
---
description: units rule for rocket
metadata:
  type: feedback
---

## Units are SI in code, converted only in the UI
id: m-rktunits | date: 2026-02-27
Never store psi or Fahrenheit; convert at the display layer.
#FILE repos/acme/rocket/workshop_log.md
---
description: workshop odds and ends
metadata:
  type: project
---
@filler 10

The calibration jig lives in cabinet C3, second shelf, next to the torque wrench.

@filler 10
#FILE repos/acme/rocket/access.md
---
description: stand access
metadata:
  type: project
---

## Test stand badge reader is the HID Omnikey unit in the north corridor
id: m-rktbadge1 | date: 2026-02-05
Visitors are signed in at the desk first.

## Door access moved to keypad codes rotated monthly
id: m-rktbadge2 | date: 2026-10-05 | supersedes: m-rktbadge1
The reader was removed; codes change on the first of each month.
#FILE repos/acme/zebra/routing.md
---
description: route solver
metadata:
  type: project
---

## Route solver time limit is 30 seconds
id: m-zbrroute1 | date: 2026-02-10
Single depot plans finish well inside that.

## Route solver time limit is 90 seconds because Tuesday depots have 400 stops
id: m-zbrroute2 | date: 2026-08-15 | supersedes: m-zbrroute1
The 30 second cap truncated large plans.
#FILE repos/acme/zebra/db.md
---
description: database
metadata:
  type: project
---

## Postgres listens on port 5433
id: m-zbrdb1 | date: 2026-04-01
Direct connection, no pooler.

## Postgres is reached on port 6543 behind pgbouncer
id: m-zbrdb2 | date: 2026-09-09 | supersedes: m-zbrdb1
Transaction pooling, so no session level prepared statements.
#FILE repos/acme/zebra/rollout.md
---
description: rollout progress
metadata:
  type: project
---

## Zebra rollout state: pilot city Lisbon is live
id: m-zbrroll1 | date: 2026-07-01
Twelve depots, forty couriers.

## Zebra rollout state: Porto added as second pilot city
id: m-zbrroll2 | date: 2026-10-12
Porto went live with six depots.

Rollout overview: pilots first, then Spain; no date promised to the board.
#FILE repos/acme/zebra/billing.md
---
description: billing jobs
metadata:
  type: project
---
Invoices are generated on the 3rd of each month at 02:00 UTC by the cron job invoicer.
#FILE repos/acme/zebra/fuel.md
---
description: pricing
metadata:
  type: project
---

## Fuel surcharge formula: base times 1.07 above 1.80 EUR per litre
id: m-zbrfuel | date: 2026-06-18
Applied per delivery, rounded up to the cent.
#FILE repos/acme/zebra/holidays.md
---
description: depot calendar
metadata:
  type: project
---

## Depot calendar skips the national holidays in holidays.yaml
id: m-zbrhol | date: 2026-03-30
Regional holidays are added by hand.
#FILE repos/acme/zebra/paging.md
---
description: paging
metadata:
  type: project
---

## Courier pager rotation is handled by the OpsGenie schedule zebra-night
id: m-zbrpg1 | date: 2026-03-12
Rotation changes weekly on Monday.

## Paging for couriers lives in PagerDuty service zebra-couriers
id: m-zbrpg2 | date: 2026-09-21 | supersedes: m-zbrpg1
The vendor was swapped in September.
#FILE repos/acme/zebra/old_plan.md
---
description: first plan
metadata:
  type: project
---
Kickoff plan with Gantt milestones, sprint zero in January, go-live promised for June.
#FILE repos/acme/zebra/plan.md
---
description: current plan
metadata:
  type: project
---

## Zebra plan replaced by a rolling quarterly roadmap
id: m-zbrplan | date: 2026-05-14 | supersedes: repos/acme/zebra/old_plan.md
Milestones are reviewed every quarter instead.
#FILE repos/pixel/lantern/thumbnails.md
---
description: thumbnails
metadata:
  type: project
---

## Thumbnails are generated at 320 px with libvips
id: m-ltnthumb1 | date: 2026-03-15
One size for every screen.

## Thumbnails moved to 480 px for retina screens
id: m-ltnthumb2 | date: 2026-10-02 | supersedes: m-ltnthumb1
Generated at upload time.
#FILE repos/pixel/lantern/auth.md
---
description: login
metadata:
  type: project
---

## Login uses magic links that expire in 15 minutes
id: m-ltnauth | date: 2026-04-22
No passwords are stored.
#FILE repos/pixel/lantern/release.md
---
description: store releases
metadata:
  type: project
---

## Lantern 3.1 is in beta
id: m-ltnrel1 | date: 2026-10-20
Fifty testers.

## Lantern 3.2 submitted to the app store
id: m-ltnrel2 | date: 2026-11-28
Review usually takes two days.
#FILE repos/pixel/lantern/perf.md
---
description: performance
metadata:
  type: project
---
Gallery scroll drops frames when more than 2000 tiles are mounted; virtualise past 1500.
#FILE repos/pixel/lantern/feedback_exports.md
---
description: lantern code style
metadata:
  type: feedback
---

## No default exports in lantern, named exports only
id: m-ltnexports | date: 2026-03-03
Keeps renames greppable.
#FILE repos/pixel/lantern/cdn.md
---
description: media hosting
metadata:
  type: project
---

## Images are served from the Oregon bucket lantern-media-west
id: m-ltncdn1 | date: 2026-02-18
Single region.

## Images are served from bucket lantern-media-eu
id: m-ltncdn2 | date: 2026-09-30 | supersedes: m-ltncdn1
Moved for latency in Europe.
#FILE repos/pixel/lantern/upload_notes.md
---
description: upload pipeline scratch notes
metadata:
  type: project
---
@filler 10

The EXIF stripping step runs before upload, never after, so the server never sees camera location data.

@filler 10
#FILE dirs/scratch-ab12cd34/sandbox.md
---
description: scratch experiments
metadata:
  type: project
---
Scratch experiments: sqlite fts5 tokenizer comparison, porter beats trigram on recall for short queries.
#FILE dirs/scratch-ab12cd34/bench_notes.md
---
description: scratch bench log
metadata:
  type: project
---
2026-11-03 tried a bloom filter in front of the lookup, no gain.
2026-11-09 switched the lookup to a sorted array, twice as fast.
#FILE dirs/scratch-ab12cd34/ideas.md
---
description: ideas
metadata:
  type: project
---

## Idea: replace the cron entry with systemd timers
id: m-scrtimer | date: 2026-10-14
Timers log to the journal and survive reboots.
#QUESTIONS
exact | repos/acme/rocket | nozzle gimbal servo overheats | m-rktgimbal
exact | repos/acme/rocket | purge valve V7 sticks on the nitrogen line | repos/acme/rocket/purge.md
exact | repos/acme/zebra | what is the route solver time limit | m-zbrroute2
exact | repos/acme/zebra | when does the invoicer cron job generate invoices | repos/acme/zebra/billing.md
exact | repos/acme/zebra | fuel surcharge formula per litre | m-zbrfuel
exact | repos/pixel/lantern | how long do magic links expire | m-ltnauth
exact | repos/pixel/lantern | gallery tiles drop frames, when to virtualise | repos/pixel/lantern/perf.md
exact | repos/acme/rocket | which cabinet holds the calibration jig | repos/acme/rocket/workshop_log.md
exact | repos/pixel/lantern | when does EXIF stripping run relative to upload | repos/pixel/lantern/upload_notes.md
exact | dirs/scratch-ab12cd34 | sqlite fts5 tokenizer porter versus trigram | dirs/scratch-ab12cd34/sandbox.md
exact | repos/acme/rocket | when are production deploys frozen on Fridays | m-globfreeze
exact | repos/acme/rocket | how should commit messages be written | global/feedback_commits.md
exact | repos/acme/rocket | thrust calibration constant N per count | repos/acme/rocket/thrust.md
exact | repos/acme/rocket | telemetry sampling rate | m-rkttel3
exact | repos/pixel/lantern | default exports or named exports | m-ltnexports
reworded | repos/acme/rocket | why does the steering motor for the exhaust cone get hot | m-rktgimbal
reworded | repos/acme/rocket | which flushing shutoff gets stuck when pressure of the inert supply is low | repos/acme/rocket/purge.md
reworded | repos/acme/zebra | how long may the pathfinding optimiser think per plan | m-zbrroute2
reworded | repos/acme/zebra | when do clients receive their payment requests | repos/acme/zebra/billing.md
reworded | repos/pixel/lantern | how long is the one-time sign-in URL valid for | m-ltnauth
reworded | repos/acme/zebra | what do we charge extra when diesel gets pricey | m-zbrfuel
reworded | dirs/scratch-ab12cd34 | which word-splitting approach gave better lookup quality for brief searches | dirs/scratch-ab12cd34/sandbox.md
reworded | repos/acme/rocket | what is forbidden on the last working day of the week in the afternoon | m-globfreeze
reworded | repos/acme/rocket | does this developer enjoy object-relational mappers | global/user_profile.md
reworded | repos/pixel/lantern | at what point are GPS tags taken out of a photo relative to transfer | repos/pixel/lantern/upload_notes.md
reworded | repos/acme/rocket | where do we keep the alignment fixture | repos/acme/rocket/workshop_log.md
latest | repos/acme/rocket | what is the current status of the igniter timing refactor | m-rktign3
latest | repos/acme/rocket | what is the latest release version | m-rktrel3
latest | repos/acme/zebra | where did we stop on the rollout | m-zbrroll2
latest | repos/pixel/lantern | what is the latest state of the store submission | m-ltnrel2
latest | repos/acme/rocket | where did we leave off | repos/acme/rocket/status_log.md
latest | repos/acme/zebra | latest state of the pilot cities | m-zbrroll2
latest | repos/pixel/lantern | current state of thumbnails | m-ltnthumb2
latest | repos/acme/rocket | what is the current status of the telemetry stream | m-rkttel3
missing | repos/acme/rocket | what is the status of the falcon repo | 
missing | repos/acme/rocket | how is the quasar release going | 
missing | repos/acme/zebra | what did we decide about the mercury billing service | 
missing | repos/pixel/lantern | which port does the vega database use | 
missing | repos/acme/rocket | what sampling rate does the comet telemetry stream use | 
missing | repos/acme/zebra | where is the nebula route solver deployed | 
unrelated | repos/acme/rocket | write a haiku about autumn leaves | 
unrelated | repos/acme/zebra | how do I reverse a linked list in python | 
unrelated | repos/pixel/lantern | thanks, that looks good | 
unrelated | global | what is the capital of Australia | 
unrelated | repos/acme/rocket | explain the difference between TCP and UDP | 
unrelated | repos/acme/zebra | summarize this paragraph in two sentences | 
unrelated | repos/pixel/lantern | convert this json to yaml | 
unrelated | dirs/scratch-ab12cd34 | give me a recipe for banana bread | 
superseded | repos/acme/zebra | which OpsGenie schedule handles the courier pager rotation | !m-zbrpg1
superseded | repos/acme/rocket | HID Omnikey badge reader in the north corridor | !m-rktbadge1
superseded | repos/pixel/lantern | images from the Oregon bucket lantern-media-west | !m-ltncdn1
superseded | repos/acme/zebra | kickoff plan with Gantt milestones and sprint zero | !repos/acme/zebra/old_plan.md
superseded | repos/acme/rocket | black line length 100 columns | !m-globblack1
superseded | repos/acme/rocket | telemetry 200 Hz sampling rate | !m-rkttel1,!m-rkttel2
superseded | repos/acme/zebra | postgres port 5433 direct connection | !m-zbrdb1
