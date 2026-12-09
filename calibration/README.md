# Calibration inbox

The Pi pushes photos and readings here with `python3 calibrate.py upload`
(or automatically from the ice-calibrate timer). Each upload also posts a
comment on the "Calibration inbox" pull request, which tells Claude to work
out new digit boxes and push a fixed `config.json` to `main`.

This branch is never merged. `calibration/latest/` is the newest upload;
older ones are in the branch history.
