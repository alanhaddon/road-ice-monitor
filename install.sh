#!/bin/bash
# Road Ice Monitor installer for Raspberry Pi OS.
# Run from inside the road-ice-monitor folder:   bash install.sh
set -e
cd "$(dirname "$0")"
echo "Installing fswebcam (webcam photos), ssocr, numpy + Pillow (digit reading) and gpiozero (LEDs)..."
sudo apt-get update
sudo apt-get install -y fswebcam ssocr python3-gpiozero python3-numpy python3-pil
sudo usermod -aG video,gpio "$USER" || true
mkdir -p data

echo "Checking the model files..."
python3 -c "import predict_ice as P; P.load_model('ice_model.json'); P.load_model('ice_model_no_checks.json'); print('models OK')"

echo "Installing the auto-start service..."
sed "s#__DIR__#$(pwd)#g; s#__USER__#$USER#g" ice-monitor.service | sudo tee /etc/systemd/system/ice-monitor.service > /dev/null
sed "s#__DIR__#$(pwd)#g; s#__USER__#$USER#g" ice-calibrate.service | sudo tee /etc/systemd/system/ice-calibrate.service > /dev/null
sudo cp ice-calibrate.timer /etc/systemd/system/ice-calibrate.timer
sudo systemctl daemon-reload
echo
echo "Done. Next steps (see README.md):"
echo "  1. python3 console_reader.py --test   (check all three numbers match the console)"
echo "  2. if not: --snapshot, then fix digit_boxes in config.json (see README)"
echo "  3. sudo systemctl enable --now ice-monitor   to start it now and on every boot"
echo "  4. optional, automatic calibration: add a GitHub token (README), then"
echo "     sudo systemctl enable --now ice-calibrate.timer"
