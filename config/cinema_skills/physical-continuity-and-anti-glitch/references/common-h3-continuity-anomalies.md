# Common H3 Video Generation Continuity Anomalies

## High-Signal Checks to Prevent Artifacts
- **Unanchored Entrances**: Avoid vague descriptions where a second performer suddenly appears mid-shot without walking in from off-frame or already being seated/standing in the established space.
- **Unmotivated Camera Orbit + Complex Action**: Combining fast 360-degree camera orbit with two-person prop handoffs frequently causes limb distortion and prop disappearance; flag conflicting motion vs staging demands if they break spatial logic.
- **Dialogue Overflow**: Verify every `beat.dialogue[].end_s` fits inside its assigned shot/cut interval under rule `H3_TIMING`.
- **Generic Pronoun or Label Drift**: Flag when a defined character or key prop degrades into a generic noun (`a figure`, `a man`, `the weapon`, `一道人影`) instead of keeping its bound `<Subject N>` / `<Picture N>` or registered name.
- **Cross-Batch Lazy Reference**: Flag self-containment breaks such as `previous shot`, `continuing from the previous clip`, `承接上一段`, or `为下一段` inside a shot body; each shot must describe its own opening state concretely.
- **Persistent Appendage or Held Prop Omission**: When a character wears or carries a persistent visual element across shots (cloak, wings, long polearm, lantern), verify that subsequent shots still name and anchor it so it does not vanish mid-sequence.
- **Short-Beat Action Overload**: Flag short beats (`<= 5s`) packed with three or more sequential core actions that risk truncated endings or teleporting limbs; recommend splitting across adjacent shots.
- **Ultra-Short Internal Cut Drop Risk**: Flag advisory risk when an internal cut interval is very short (`<= 1.5s`), because video generation models may swallow the cut or blend adjacent poses; suggest unmistakable visual framing changes without altering locked shot durations or `editorial_timing_plan` offsets.
- **Contact Interface Geometry & No-Invented-Structure Discipline**: When performers interact with doors, hatches, windows, hinges, handles, or latches, specify which side the camera views, exact opening placement, opening trajectory, and permitted contact points; flag any invented structural element (steps, platforms, extra hatches, ledges) not present in approved scene or prop masters.
