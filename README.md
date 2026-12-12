# Myzone to intervals.icu sync

A Home Assistant app (add-on) repository. The app pulls sessions and heart rate from
myzonemoves.com and merges them into intervals.icu:

- Sessions only Myzone has (Blaze, yoga, Pilates, forgotten watch) are created in intervals.icu.
- Myzone heart rate is added to activities that have no heart rate (e.g. Stages Studio
  cycle classes). Existing data, including power, is never overwritten.
- Coros activities always win.

Status: skeleton only (step 1). See `docs/research.md` for the findings behind the design.

## Install

In Home Assistant: Settings > Apps > App store > ⋮ > Repositories, add this repo's URL,
then install "Myzone to intervals.icu sync".
