# Community ripple presets

Kyle Eckrich created ten effects for each screen model and shared the files and preview animations in [PR #2](https://github.com/balloob/bloomin8-home-assistant/pull/2#issuecomment-7268804465).

- `EL285TW2.zip` contains Kyle’s original gzip files. He tested them on his 28.5-inch frame.
- `EL100UF1.zip` contains raw 10-inch BIN files, turned upright from his [original archive](https://github.com/user-attachments/files/35592287/ripples_10in_untested.zip) with `scripts/orient_10_inch_ripples.py`. Heart and Rain Curtain also have a landscape version, ending in `_L`. Aircoookie checked both on 10-inch frames.
- `EL100UF1.zip` also contains Akemi and the Home Assistant logo, which Aircoookie created for both orientations and shared with their previews in [issue #4](https://github.com/balloob/bloomin8-home-assistant/issues/4#issuecomment-8295535802). The script does not produce these files.
- `EL285TW2.zip` also contains both of Aircoookie’s effects, drawn from the 10-inch files with `scripts/draw_28_inch_ripples.py`.

The Library shows the corresponding tile from Kyle’s [frame-speed preview](https://github.com/user-attachments/assets/9942609a-0dde-4950-beab-f4988d43b3b1) for both sizes. The local animations preserve the timing of that preview.
