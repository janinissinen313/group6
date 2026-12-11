To testrun:
copy .env.example as .env and modify to suit your needs
cd to /device/ device directory
remove the old .venv directory - bash: rm -rf .venv
create new .venv virtual environment - bash: python3 -m venv .venv --system-site-packages
activate the virtual environment - bash: source .venv/bin/activate
upgrade pip - bash: pip install --upgrade pip
install dependencies - bash: pip install -r requirements.txt
run the application - bash: python send_telemetry.py
~/device/GroupH/device $ wget https://github.com/adafruit/Adafruit_CircuitPython_framebuf/raw/main/examples/font5x8.bin - NEEDED FOR OLED DISPLAY IF NOT INCLUDED IN DIRECTORY

To make this application run on startup:
make sure that all the dependencies are installed for the environment as in the part before
create new systemd service file:
    sudo nano /etc/systemd/system/grouph-device.service
add the contents of the following text and modify as per needs, replace your_user_name_here with your username
----------------------------------------------------------------
[Unit]
Description=GroupH Device OLED App
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=your_user_name_here
WorkingDirectory=/home/your_user_name_here/device/GroupH/device
ExecStart=/home/your_user_name_here/device/GroupH/device/.venv/bin/python /home/your_user_name_here/device/GroupH/device/main.py
Restart=on-failure
RestartSec=5
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
-----------------------------------------------------------------
save the file when complete. after this, you need to set the service as enabled with the following commands
    sudo systemctl daemon-reload
    sudo systemctl enable grouph-device.service
you also can start the service by hand like this
    sudo systemctl start grouph-device.service
    sudo systemctl status grouph-device.service
reboot and check if the application has started.