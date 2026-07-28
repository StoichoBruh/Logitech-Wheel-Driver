import time
import threading
import tkinter as tk
from tkinter import ttk
import pygame
import pygetwindow as gw
from logidrivepy import LogitechController


class SteeringWheelEngine:
    """Direct drive steering engine with smooth kinetic dampening on release."""
    def __init__(self):
        pygame.init()
        pygame.joystick.init()
        if pygame.joystick.get_count() == 0:
            raise RuntimeError("No wheel detected via Pygame.")

        self.joystick = pygame.joystick.Joystick(0)
        self.joystick.init()

        active_window = gw.getActiveWindow()
        if not active_window:
            raise RuntimeError("Click inside terminal window before running GUI.")

        self.controller = LogitechController()
        self.controller.steering_initialize(False)
        time.sleep(0.5)

        try:
            self.controller.logi_stop_auto_centering_spring(0)
        except AttributeError:
            pass

        # State Variables
        self.target_angle = 0.0
        self.max_force_pct = 100.0
        self.running = True

        # Direct Keyboard Mode Flags
        self.kb_mode_active = False
        self.key_a_pressed = False
        self.key_d_pressed = False

        self.current_angle = 0.0
        self.applied_force = 0.0
        self.status_state = "IDLE"

        # Control Loop Thread
        self.thread = threading.Thread(target=self._control_loop, daemon=True)
        self.thread.start()

    def get_raw_angle(self) -> float:
        pygame.event.pump()
        return self.joystick.get_axis(0) * 450.0

    def _control_loop(self):
        kp = 2.4
        ki = 0.08
        kd = 0.22

        integral_error = 0.0
        last_error = 0.0
        last_angle = self.get_raw_angle()
        last_time = time.time()

        while self.running:
            self.controller.logi_update()
            curr_time = time.time()
            dt = max(0.001, curr_time - last_time)

            self.current_angle = self.get_raw_angle()
            
            # Estimate speed (deg/sec)
            wheel_speed = abs(self.current_angle - last_angle) / dt
            wheel_dir = 1.0 if (self.current_angle - last_angle) >= 0 else -1.0
            last_angle = self.current_angle

            is_turning_left = self.key_a_pressed and not self.key_d_pressed
            is_turning_right = self.key_d_pressed and not self.key_a_pressed

            # ----------------------------------------------------
            # MODE 1: DIRECT DRIVE WITH SMOOTH SMOOTH DAMPENING
            # ----------------------------------------------------
            if self.kb_mode_active:
                if is_turning_left:
                    raw_force = -self.max_force_pct
                    self.status_state = "TURNING LEFT"
                elif is_turning_right:
                    raw_force = self.max_force_pct
                    self.status_state = "TURNING RIGHT"
                else:
                    # Key Released: Apply soft, fixed damping resistance only while spinning fast
                    if wheel_speed > 25.0:
                        # Fixed low-power drag (no high PID spikes = zero vibration)
                        damp_power = 20.0
                        raw_force = -damp_power if wheel_dir > 0 else damp_power
                        self.status_state = "SMOOTH BRAKING"
                    else:
                        # Instant total cut
                        raw_force = 0.0
                        self.status_state = "RELEASED (FREEWHEEL)"

                self.target_angle = self.current_angle

            # ----------------------------------------------------
            # MODE 2: MANUAL TARGET LOCK (TOGGLE OFF)
            # ----------------------------------------------------
            else:
                error = self.target_angle - self.current_angle
                abs_error = abs(error)

                error_rate = (error - last_error) / dt
                last_error = error

                if abs_error <= 0.3:
                    raw_force = 0.0
                    integral_error = 0.0
                    self.status_state = "TARGET LOCKED"
                elif abs_error <= 3.0:
                    integral_error += error * dt
                    integral_error = max(-10.0, min(10.0, integral_error))
                    friction_boost = 11.0 if error > 0 else -11.0
                    pid = (kp * error) + (ki * integral_error) + (kd * error_rate)
                    raw_force = pid + friction_boost
                    self.status_state = "FINE ALIGNING"
                elif abs_error > 15.0:
                    raw_force = self.max_force_pct if error > 0 else -self.max_force_pct
                    integral_error = 0.0
                    self.status_state = "SLEWING"
                else:
                    ramp_factor = (abs_error - 3.0) / 12.0
                    target_power = 35.0 + (ramp_factor * (self.max_force_pct - 35.0))
                    pid = (kp * error) + (kd * error_rate)
                    base_force = target_power if error > 0 else -target_power
                    raw_force = base_force + (pid * 0.3)
                    integral_error = 0.0
                    self.status_state = "APPROACHING TARGET"

            last_time = curr_time
            clamped_force = max(-self.max_force_pct, min(self.max_force_pct, raw_force))
            sdk_command = int(-clamped_force)

            self.applied_force = sdk_command
            self.controller.LogiPlayConstantForce(0, sdk_command)

            time.sleep(0.003)

    def close(self):
        self.running = False
        if self.thread.is_alive():
            self.thread.join(timeout=1.0)
        self.controller.LogiStopConstantForce(0)
        self.controller.steering_shutdown()
        pygame.quit()


class WheelGUI:
    def __init__(self, root: tk.Tk, engine: SteeringWheelEngine):
        self.root = root
        self.engine = engine
        self.root.title("Logitech Steering Wheel Direct Driver")
        self.root.geometry("520x680")
        self.root.resizable(False, False)

        self.style = ttk.Style()
        self.style.theme_use("clam")

        self.preset_buttons = []
        self.setup_ui()
        self.bind_keyboard()
        self.update_telemetry()

    def setup_ui(self):
        title_frame = ttk.Frame(self.root, padding=15)
        title_frame.pack(fill=tk.X)
        title_lbl = ttk.Label(
            title_frame, text="Logitech Steering Wheel Controller", font=("Segoe UI", 14, "bold")
        )
        title_lbl.pack(anchor=tk.W)

        # Keyboard Direct Drive Card
        kb_card = ttk.LabelFrame(self.root, text=" Direct Keyboard Steer ", padding=12)
        kb_card.pack(fill=tk.X, padx=15, pady=5)

        self.kb_enable_var = tk.BooleanVar(value=False)
        self.kb_check = ttk.Checkbutton(
            kb_card, text="ENABLE A/D DRIVE (No Vibration Friction Stop) [Space]",
            variable=self.kb_enable_var, command=self.on_kb_toggle
        )
        self.kb_check.pack(anchor=tk.W, pady=4)

        # Target Positions & Power Limit
        self.ctrl_card = ttk.LabelFrame(self.root, text=" Target Position & Power Limit ", padding=12)
        self.ctrl_card.pack(fill=tk.X, padx=15, pady=5)

        ttk.Label(self.ctrl_card, text="Target Angle (Degrees):", font=("Segoe UI", 10)).pack(anchor=tk.W)
        self.angle_var = tk.DoubleVar(value=0.0)
        self.angle_slider = ttk.Scale(
            self.ctrl_card, from_=-450.0, to=450.0, variable=self.angle_var, command=self.on_angle_slide
        )
        self.angle_slider.pack(fill=tk.X, pady=5)

        self.angle_val_lbl = ttk.Label(self.ctrl_card, text="0.0°", font=("Segoe UI", 12, "bold"))
        self.angle_val_lbl.pack(anchor=tk.E)

        ttk.Label(self.ctrl_card, text="Quick Angle Presets:", font=("Segoe UI", 10)).pack(anchor=tk.W, pady=(8, 4))
        btn_frame = ttk.Frame(self.ctrl_card)
        btn_frame.pack(fill=tk.X)

        presets = [-180, -90, -45, 0, 45, 90, 180]
        for p in presets:
            btn = ttk.Button(btn_frame, text=f"{p}°", width=6, command=lambda val=float(p): self.set_preset(val))
            btn.pack(side=tk.LEFT, expand=True, padx=2)
            self.preset_buttons.append(btn)

        ttk.Separator(self.ctrl_card, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=12)

        ttk.Label(self.ctrl_card, text="Motor Power Output (%):", font=("Segoe UI", 10)).pack(anchor=tk.W)
        self.force_var = tk.DoubleVar(value=100.0)
        self.force_slider = ttk.Scale(
            self.ctrl_card, from_=10.0, to=100.0, variable=self.force_var, command=self.on_force_slide
        )
        self.force_slider.pack(fill=tk.X, pady=5)

        self.force_val_lbl = ttk.Label(self.ctrl_card, text="100%", font=("Segoe UI", 11, "bold"))
        self.force_val_lbl.pack(anchor=tk.E)

        # Telemetry Card
        telem_card = ttk.LabelFrame(self.root, text=" Telemetry & Status ", padding=12)
        telem_card.pack(fill=tk.X, padx=15, pady=5)

        f1 = ttk.Frame(telem_card)
        f1.pack(fill=tk.X, pady=2)
        ttk.Label(f1, text="Current Wheel Angle:", font=("Segoe UI", 10)).pack(side=tk.LEFT)
        self.curr_angle_lbl = ttk.Label(f1, text="0.0°", font=("Segoe UI", 10, "bold"))
        self.curr_angle_lbl.pack(side=tk.RIGHT)

        f2 = ttk.Frame(telem_card)
        f2.pack(fill=tk.X, pady=2)
        ttk.Label(f2, text="Active Motor State:", font=("Segoe UI", 10)).pack(side=tk.LEFT)
        self.mode_lbl = ttk.Label(f2, text="MANUAL TARGET LOCK", font=("Segoe UI", 10, "bold"))
        self.mode_lbl.pack(side=tk.RIGHT)

        self.force_meter = ttk.Progressbar(telem_card, orient=tk.HORIZONTAL, mode="determinate", maximum=100)
        self.force_meter.pack(fill=tk.X, pady=(6, 0))

        stop_btn = ttk.Button(self.root, text="Stop & Center Wheel", command=self.emergency_reset)
        stop_btn.pack(fill=tk.X, padx=15, pady=10)

    def bind_keyboard(self):
        """Window keyboard listeners for A/D steering."""
        self.root.bind("<KeyPress-a>", self.on_key_press)
        self.root.bind("<KeyPress-A>", self.on_key_press)
        self.root.bind("<KeyRelease-a>", self.on_key_release)
        self.root.bind("<KeyRelease-A>", self.on_key_release)

        self.root.bind("<KeyPress-d>", self.on_key_press)
        self.root.bind("<KeyPress-D>", self.on_key_press)
        self.root.bind("<KeyRelease-d>", self.on_key_release)
        self.root.bind("<KeyRelease-D>", self.on_key_release)

        self.root.bind("<KeyPress-space>", self.on_space_toggle)

    def on_key_press(self, event):
        k = event.keysym.lower()
        if k == 'a':
            self.engine.key_a_pressed = True
        elif k == 'd':
            self.engine.key_d_pressed = True

    def on_key_release(self, event):
        k = event.keysym.lower()
        if k == 'a':
            self.engine.key_a_pressed = False
        elif k == 'd':
            self.engine.key_d_pressed = False

    def on_space_toggle(self, event):
        self.kb_enable_var.set(not self.kb_enable_var.get())
        self.on_kb_toggle()

    def on_kb_toggle(self):
        enabled = self.kb_enable_var.get()
        self.engine.kb_mode_active = enabled

        state = "disabled" if enabled else "normal"
        self.angle_slider.config(state=state)
        for btn in self.preset_buttons:
            btn.config(state=state)

        if enabled:
            self.engine.target_angle = self.engine.current_angle

    def on_angle_slide(self, val):
        if not self.engine.kb_mode_active:
            angle = round(float(val), 1)
            self.angle_val_lbl.config(text=f"{angle:+.1f}°")
            self.engine.target_angle = angle

    def set_preset(self, angle: float):
        if not self.engine.kb_mode_active:
            self.angle_var.set(angle)
            self.angle_val_lbl.config(text=f"{angle:+.1f}°")
            self.engine.target_angle = angle

    def on_force_slide(self, val):
        force_pct = round(float(val), 0)
        self.force_val_lbl.config(text=f"{int(force_pct)}%")
        self.engine.max_force_pct = force_pct

    def emergency_reset(self):
        if self.engine.kb_mode_active:
            self.kb_enable_var.set(False)
            self.on_kb_toggle()
        self.set_preset(0.0)

    def update_telemetry(self):
        curr_ang = self.engine.current_angle
        applied_f = self.engine.applied_force
        state_text = self.engine.status_state

        self.curr_angle_lbl.config(text=f"{curr_ang:+.1f}°")
        self.mode_lbl.config(text=state_text)

        if self.engine.kb_mode_active:
            self.angle_var.set(curr_ang)
            self.angle_val_lbl.config(text=f"{curr_ang:+.1f}°")

        self.force_meter["value"] = abs(applied_f)

        if self.engine.running:
            self.root.after(33, self.update_telemetry)


def main():
    try:
        engine = SteeringWheelEngine()
    except Exception as e:
        print(f"[Error Initializing Engine]: {e}")
        return

    root = tk.Tk()
    gui = WheelGUI(root, engine)

    def on_closing():
        engine.close()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_closing)
    root.mainloop()


if __name__ == "__main__":
    main()