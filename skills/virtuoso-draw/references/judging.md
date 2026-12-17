# Judging drawings: pick the best of several

Use this when several drawings of the same circuit exist (several agents, or
several attempts) and one must be kept.

## Procedure

1. **Gate on correctness.** Run
   `vdraw score A B C ... --sheet sheet.png`. Only candidates marked
   `correct` (check pass, no errors, grade `match`) can win. Never pick an
   incorrect drawing for its looks.
2. **Look at the sheet.** Open `sheet.png` and judge each correct candidate
   with the rubric below. Look at the picture; do not judge from the numbers.
3. **Score each rubric item 0–2** for each candidate, and write one sentence
   of evidence per item ("M1/M2 mirrored about x = 3; tail centred").
4. **Decide.** Highest rubric total wins. If totals tie, the lower `vdraw
   score` metric wins. If a candidate has a flaw that would confuse a reader
   (a wire hidden along a part, a label on the wrong wire, a crossing that
   looks like a junction), it cannot win even with a higher total.
5. **Report** the winner, the totals, the evidence lines, and what the best
   loser did better (that can be applied to the winner with a few edits).
6. **Optionally improve the winner** by applying the loser's better idea as
   an edit batch, then check, grade and judge again.

## Rubric (0 = poor, 1 = acceptable, 2 = good)

| Item | Good looks like |
| --- | --- |
| Signal flow | Inputs on the left, outputs on the right; the main path reads left to right |
| Supply and ground | Positive supply rail on top, ground at the bottom (local ground symbols, named supply stubs, or one rail), no supply wire wandering through the middle |
| Symmetry | Differential pairs, mirrors and loads are mirror images about one axis; the tail or bias sits on the axis |
| Grouping | Parts that work together (a mirror, a cascode stack, a bias branch) sit together; stacks are vertical |
| Wiring | Short, straight, few bends; no wire runs along a part's body; T-junctions rather than four-way joins |
| Crossings | Few, and only where unavoidable; none in the signal path if there is a way around |
| Labels | Every important net named once, on a straight stretch, readable, not touching other text |
| Space | Even spacing, no cramped corner, no large empty area; the whole drawing has a sensible aspect ratio |

Total: 0–16.

## Notes

- `vdraw score` metrics (crossings, bends, wire length, area, overlaps,
  wires through parts, warnings) are facts to quote as evidence; they are not
  the decision.
- Judge the drawing as a designer would read it in Virtuoso: the editor shows
  the same symbols and wires the build will create.
