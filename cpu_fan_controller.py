"""
CPU monitor + fan controller (Linux)

Single-file Python program using PyQt6 + psutil.

Features:
 - Shows current CPU frequency and temperatures
 - Shows available fan RPM readings (if detected)
 - Detects PWM-capable hwmon pwm* interfaces under /sys/class/hwmon/
 - Allows manual control of fan % (0-100%) per detected pwm file
 - Provides "Auto (temperature)" and "Auto (frequency)" profile modes with simple mapping

Requirements:
 - Linux with hwmon/pwm support (most desktop/laptop motherboards and many SBCs)
 - Python 3.8+
 - PyQt6 (`pip install PyQt6`) or PySide6 (minor edits)
 - psutil (`pip install psutil`)
 - run with root or capabilities required to write /sys/class/hwmon/... pwm files (e.g. via sudo)

Important safety notes:
 - Incorrect writes to sysfs can leave fans off or at full speed. Use with caution.
 - This program writes integer values 0..255 to pwm files; 255 = 100% per kernel hwmon. See kernel documentation.
   https://www.kernel.org/doc/Documentation/hwmon/sysfs-interface

References:
 - psutil for cpu freq & sensors (cross-platform reading). On Linux psutil returns live CPU freq/temps. https://psutil.readthedocs.io/
 - ArchWiki: Fan speed control (practical guidance for pwmconfig, lm-sensors and fancontrol). https://wiki.archlinux.org/title/Fan_speed_control
 - Kernel hwmon sysfs PWM interface docs. https://www.kernel.org/doc/Documentation/hwmon/sysfs-interface

"""

import sys
import os
import glob
import time
from functools import partial

try:
    from PyQt6.QtWidgets import (
        QApplication, QWidget, QLabel, QVBoxLayout, QHBoxLayout, QPushButton,
        QSlider, QComboBox, QGroupBox, QFormLayout, QSpinBox, QCheckBox
    )
    from PyQt6.QtCore import Qt, QTimer
except Exception as e:
    raise SystemExit("PyQt6 is required: pip install PyQt6")

try:
    import psutil
except Exception as e:
    raise SystemExit("psutil is required: pip install psutil")

# ------------ Helpers for hwmon pwm detection & control (Linux) ------------

def find_pwm_interfaces():
    """Return list of dicts for pwm-capable interfaces found under /sys/class/hwmon.
    Each dict: {"pwm_path": path_to_pwm, "enable_path": path_to_enable_or_None, "label": label}
    """
    hwmons = glob.glob('/sys/class/hwmon/hwmon*')
    results = []
    for hw in hwmons:
        # try to get a human label if present
        label_file = os.path.join(hw, 'name')
        label = None
        if os.path.exists(label_file):
            try:
                with open(label_file, 'r') as f:
                    label = f.read().strip()
            except Exception:
                label = None
        # find pwm files
        pwms = glob.glob(os.path.join(hw, 'pwm*'))
        for pwm in pwms:
            # skip pwm*_enable files (we will attach enable path separately)
            if pwm.endswith('_enable'):
                continue
            # ensure this is a regular pwm: e.g. /sys/class/hwmon/hwmon0/pwm1
            if os.path.isfile(pwm):
                enable_path = None
                candidate = pwm + '_enable'
                if os.path.exists(candidate):
                    enable_path = candidate
                results.append({
                    'pwm_path': pwm,
                    'enable_path': enable_path,
                    'label': label or os.path.basename(hw)
                })
    return results


def write_pwm_value(pwm_path, percent):
    """Write percent (0..100) to pwm_path as kernel expects 0..255 integer.
    Returns True on success, False otherwise.
    Requires write permission (root).
    """
    try:
        val = int(max(0, min(100, percent)) * 255 / 100)
        with open(pwm_path, 'w') as f:
            f.write(str(val))
        return True
    except PermissionError:
        return False
    except Exception:
        return False

# ----------------- GUI -----------------

class FanControllerGUI(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle('CPU Monitor & Fan Controller (Linux)')
        self.resize(600, 380)

        self.pwm_interfaces = find_pwm_interfaces()

        # UI elements
        layout = QVBoxLayout()

        # Info labels
        self.freq_label = QLabel('CPU freq: - MHz')
        self.temp_label = QLabel('CPU temps: -')
        self.fans_label = QLabel('Fans: -')
        layout.addWidget(self.freq_label)
        layout.addWidget(self.temp_label)
        layout.addWidget(self.fans_label)

        # Control mode
        mode_box = QGroupBox('Control mode')
        mode_layout = QHBoxLayout()
        self.mode_combo = QComboBox()
        self.mode_combo.addItems(['Manual', 'Auto (temperature)', 'Auto (frequency)'])
        mode_layout.addWidget(self.mode_combo)
        self.auto_enable_checkbox = QCheckBox('Enable automatic control')
        self.auto_enable_checkbox.setChecked(False)
        mode_layout.addWidget(self.auto_enable_checkbox)
        mode_box.setLayout(mode_layout)
        layout.addWidget(mode_box)

        # Auto controls (temp)
        auto_group = QGroupBox('Auto parameters')
        auto_form = QFormLayout()
        self.min_temp_spin = QSpinBox(); self.min_temp_spin.setRange(20, 90); self.min_temp_spin.setValue(40)
        self.max_temp_spin = QSpinBox(); self.max_temp_spin.setRange(30, 110); self.max_temp_spin.setValue(80)
        self.min_freq_spin = QSpinBox(); self.min_freq_spin.setRange(500, 4000); self.min_freq_spin.setValue(800)
        self.max_freq_spin = QSpinBox(); self.max_freq_spin.setRange(1000, 6000); self.max_freq_spin.setValue(4000)
        auto_form.addRow('Min temp for fan ramp (°C):', self.min_temp_spin)
        auto_form.addRow('Max temp for fan ramp (°C):', self.max_temp_spin)
        auto_form.addRow('Min freq for ramp (MHz):', self.min_freq_spin)
        auto_form.addRow('Max freq for ramp (MHz):', self.max_freq_spin)
        auto_group.setLayout(auto_form)
        layout.addWidget(auto_group)

        # PWM controls
        pwm_group = QGroupBox('Detected PWM interfaces')
        pwm_layout = QVBoxLayout()
        self.pwm_widgets = []
        if not self.pwm_interfaces:
            pwm_layout.addWidget(QLabel('No PWM-capable interfaces detected under /sys/class/hwmon.'))
            pwm_layout.addWidget(QLabel('On many systems you need lm-sensors/kernel drivers. See /etc/fancontrol, pwmconfig or vendor utilities.'))
        else:
            for idx, iface in enumerate(self.pwm_interfaces):
                row = QHBoxLayout()
                label = QLabel(f"{iface['label']} - {os.path.basename(iface['pwm_path'])}")
                slider = QSlider(Qt.Orientation.Horizontal)
                slider.setRange(0, 100)
                slider.setValue(50)
                slider.setTickInterval(10)
                set_btn = QPushButton('Set')
                set_btn.clicked.connect(partial(self.manual_set_pwm, idx))
                row.addWidget(label)
                row.addWidget(slider)
                row.addWidget(set_btn)
                pwm_layout.addLayout(row)
                self.pwm_widgets.append({'label': label, 'slider': slider, 'btn': set_btn})
        pwm_group.setLayout(pwm_layout)
        layout.addWidget(pwm_group)

        # Start/Stop
        btn_layout = QHBoxLayout()
        self.start_btn = QPushButton('Start')
        self.stop_btn = QPushButton('Stop')
        self.stop_btn.setEnabled(False)
        btn_layout.addWidget(self.start_btn)
        btn_layout.addWidget(self.stop_btn)
        layout.addLayout(btn_layout)

        self.setLayout(layout)

        # Timer to poll sensors
        self.timer = QTimer()
        self.timer.setInterval(1000)  # 1s
        self.timer.timeout.connect(self.poll_sensors)

        self.start_btn.clicked.connect(self.start)
        self.stop_btn.clicked.connect(self.stop)

        # state
        self.running = False

    def start(self):
        self.running = True
        self.timer.start()
        self.start_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)

    def stop(self):
        self.running = False
        self.timer.stop()
        self.start_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)

    def manual_set_pwm(self, idx):
        iface = self.pwm_interfaces[idx]
        percent = self.pwm_widgets[idx]['slider'].value()
        ok = write_pwm_value(iface['pwm_path'], percent)
        if not ok:
            self.pwm_widgets[idx]['label'].setText(self.pwm_widgets[idx]['label'].text() + ' (write failed: need root?)')

    def poll_sensors(self):
        # CPU frequency
        freq = psutil.cpu_freq()
        if freq is None:
            self.freq_label.setText('CPU freq: N/A')
        else:
            # psutil returns current in MHz on Linux
            cur = getattr(freq, 'current', None)
            if cur:
                self.freq_label.setText(f'CPU freq: {cur:.0f} MHz')
            else:
                self.freq_label.setText('CPU freq: N/A')

        # Temperatures
        temps = psutil.sensors_temperatures() if hasattr(psutil, 'sensors_temperatures') else {}
        temp_str = []
        cpu_temp_val = None
        for key, entries in temps.items():
            for ent in entries:
                # show main CPU/physical entries first
                label = ent.label or key
                temp_str.append(f"{label}: {ent.current:.1f}°C")
                # heuristic: cpu temp is named 'Package id 0' or 'coretemp' or contains 'CPU'
                if cpu_temp_val is None and ('cpu' in (label or '').lower() or 'package' in (label or '').lower() or 'core' in (label or '').lower()):
                    cpu_temp_val = ent.current
        if temp_str:
            self.temp_label.setText('CPU temps: ' + ', '.join(temp_str[:6]))
        else:
            self.temp_label.setText('CPU temps: N/A (psutil may not detect sensors on this system)')

        # Fans RPMs
        fans = None
        if hasattr(psutil, 'sensors_fans'):
            try:
                fans = psutil.sensors_fans()
            except Exception:
                fans = None
        fans_str = []
        if fans:
            for key, entries in fans.items():
                for ent in entries:
                    fans_str.append(f"{ent.label or key}: {ent.current} RPM")
        if fans_str:
            self.fans_label.setText('Fans: ' + ', '.join(fans_str[:6]))
        else:
            self.fans_label.setText(self.fans_label.text() if 'N/A' not in self.fans_label.text() else 'Fans: N/A')

        # Automatic control
        if self.auto_enable_checkbox.isChecked():
            mode = self.mode_combo.currentText()
            if 'temperature' in mode.lower():
                self.apply_auto_temp(cpu_temp_val)
            elif 'frequency' in mode.lower():
                if freq is not None:
                    cur = getattr(freq, 'current', None)
                    if cur:
                        self.apply_auto_freq(cur)

    def apply_auto_temp(self, temp_c):
        if temp_c is None:
            return
        tmin = self.min_temp_spin.value()
        tmax = self.max_temp_spin.value()
        pct = self.map_range(temp_c, tmin, tmax, 20, 100)
        self.set_all_pwms(pct)

    def apply_auto_freq(self, mhz):
        fmin = self.min_freq_spin.value()
        fmax = self.max_freq_spin.value()
        pct = self.map_range(mhz, fmin, fmax, 20, 100)
        self.set_all_pwms(pct)

    @staticmethod
    def map_range(x, in_min, in_max, out_min, out_max):
        if x <= in_min:
            return out_min
        if x >= in_max:
            return out_max
        # linear map
        return int(out_min + (float(x - in_min) / (in_max - in_min)) * (out_max - out_min))

    def set_all_pwms(self, percent):
        for idx, iface in enumerate(self.pwm_interfaces):
            ok = write_pwm_value(iface['pwm_path'], percent)
            if ok:
                # update slider to show current commanded value
                self.pwm_widgets[idx]['slider'].setValue(int(percent))
            else:
                # indicate failure
                text = self.pwm_widgets[idx]['label'].text()
                if 'write failed' not in text:
                    self.pwm_widgets[idx]['label'].setText(text + ' (write failed: need root?)')


# ----------------- Main -----------------

def main():
    app = QApplication(sys.argv)
    gui = FanControllerGUI()
    gui.show()
    sys.exit(app.exec())

if __name__ == '__main__':
    main()
