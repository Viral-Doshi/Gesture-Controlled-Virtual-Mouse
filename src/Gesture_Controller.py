import math
import time
from enum import IntEnum

import cv2
import mediapipe as mp
import pyautogui


mp_hands = mp.solutions.hands
mp_drawing = mp.solutions.drawing_utils


class Gest(IntEnum):
    FIST = 0
    PINKY = 1
    RING = 2
    MID = 4
    LAST3 = 7
    INDEX = 8
    FIRST2 = 12
    LAST4 = 15
    THUMB = 16
    PALM = 31
    V_GEST = 33
    TWO_FINGER_CLOSED = 34
    PINCH_MAJOR = 35
    PINCH_MINOR = 36


class HLabel(IntEnum):
    MINOR = 0
    MAJOR = 1


class HandRecog:
    """Recognize a pose after it stays stable for several frames."""

    STABLE_FRAMES = 4

    def __init__(self, hand_label):
        self.hand_label = hand_label
        self.reset()

    def reset(self):
        self.candidate = Gest.PALM
        self.frames = 0

    def recognize(self, hand, width, height):
        if hand is None:
            self.reset()
            return Gest.PALM

        # Convert to pixels so horizontal and vertical distances use
        # the same scale on a widescreen camera.
        points = [(p.x * width, p.y * height) for p in hand.landmark]

        def distance(a, b):
            return math.hypot(
                points[a][0] - points[b][0],
                points[a][1] - points[b][1],
            )

        palm = distance(0, 9)
        if palm < 1:
            self.reset()
            return Gest.PALM

        fingers = 0
        for base in (5, 9, 13, 17):
            joint = base + 1
            tip = base + 3

            # A straight finger extends beyond its middle joint and
            # its tip is farther from the wrist than that joint.
            extended = (
                distance(base, tip) > 1.55 * distance(base, joint)
                and distance(0, tip) > distance(0, joint)
            )
            fingers = (fingers << 1) | int(extended)

        if fingers in (Gest.LAST3, Gest.LAST4) and distance(4, 8) < 0.38 * palm:
            pose = (
                Gest.PINCH_MAJOR
                if self.hand_label == HLabel.MAJOR
                else Gest.PINCH_MINOR
            )
        elif fingers == Gest.FIRST2:
            spacing = max(distance(5, 9), 1)
            if distance(8, 12) > 1.7 * spacing:
                pose = Gest.V_GEST
            elif abs(hand.landmark[8].z - hand.landmark[12].z) * width < 0.65 * palm:
                pose = Gest.TWO_FINGER_CLOSED
            else:
                pose = Gest.MID
        elif fingers in (Gest.FIST, Gest.MID, Gest.INDEX):
            pose = Gest(fingers)
        else:
            pose = Gest.PALM

        if pose != self.candidate:
            self.candidate = pose
            self.frames = 1
        else:
            self.frames += 1

        # None means the hand is visible but the new pose is settling.
        return pose if self.frames >= self.STABLE_FRAMES else None


class Controller:
    def __init__(self):
        self.armed = False
        self.dragging = False
        self.previous = None
        self.pinch_kind = None
        self.anchor = None
        self.volume = None
        self.status = "Ready"

    def release_drag(self):
        if self.dragging:
            # Allow cleanup even if moving to a screen corner triggered
            # PyAutoGUI's emergency stop.
            failsafe = pyautogui.FAILSAFE
            try:
                pyautogui.FAILSAFE = False
                pyautogui.mouseUp(button="left", _pause=False)
            finally:
                pyautogui.FAILSAFE = failsafe
                self.dragging = False

    def reset(self):
        self.release_drag()
        self.armed = False
        self.previous = None
        self.pinch_kind = None
        self.anchor = None

    def move_cursor(self, hand):
        point = hand.landmark[9]
        width, height = pyautogui.size()
        current = (point.x * width, point.y * height)

        if self.previous is None:
            self.previous = current
            return

        dx = current[0] - self.previous[0]
        dy = current[1] - self.previous[1]
        displacement = math.hypot(dx, dy)

        # Keep the anchor during tiny movements so deliberate slow
        # motion accumulates while stationary hand jitter is ignored.
        if displacement < 3:
            return

        self.previous = current
        gain = min(1.8, 0.50 + displacement / 35)
        x, y = pyautogui.position()
        x = max(1, min(width - 2, round(x + dx * gain)))
        y = max(1, min(height - 2, round(y + dy * gain)))
        pyautogui.moveTo(x, y, _pause=False)

    def change_volume(self, step):
        if self.volume is None:
            from pycaw.pycaw import AudioUtilities

            speakers = AudioUtilities.GetSpeakers()
            if hasattr(speakers, "EndpointVolume"):
                self.volume = speakers.EndpointVolume
            else:
                from ctypes import POINTER, cast
                from comtypes import CLSCTX_ALL
                from pycaw.pycaw import IAudioEndpointVolume

                endpoint = speakers.Activate(
                    IAudioEndpointVolume._iid_, CLSCTX_ALL, None
                )
                self.volume = cast(endpoint, POINTER(IAudioEndpointVolume))

        level = self.volume.GetMasterVolumeLevelScalar()
        level = max(0.0, min(1.0, level + step * 0.05))
        self.volume.SetMasterVolumeLevelScalar(level, None)
        return f"Volume {level:.0%}"

    @staticmethod
    def change_brightness(step):
        import screen_brightness_control as sbc

        current = sbc.get_brightness(display=0)
        if isinstance(current, (tuple, list)):
            current = current[0]
        level = max(0, min(100, int(current) + step * 5))
        sbc.set_brightness(level, display=0)
        return f"Brightness {level}%"

    def pinch(self, pose, hand, width, height):
        tip = hand.landmark[8]
        position = (tip.x * width, tip.y * height)

        if self.pinch_kind != pose:
            self.pinch_kind = pose
            self.anchor = position
            self.status = "Scroll" if pose == Gest.PINCH_MINOR else "Brightness / volume"
            return

        dx = position[0] - self.anchor[0]
        dy = self.anchor[1] - position[1]
        wrist, middle = hand.landmark[0], hand.landmark[9]
        palm = math.hypot(
            (wrist.x - middle.x) * width,
            (wrist.y - middle.y) * height,
        )
        if max(abs(dx), abs(dy)) < max(8, 0.30 * palm):
            return

        horizontal = abs(dx) > abs(dy)
        delta = dx if horizontal else dy
        step = 1 if delta > 0 else -1
        self.anchor = position

        if pose == Gest.PINCH_MINOR:
            if horizontal:
                pyautogui.hscroll(step * 3, _pause=False)
                self.status = "Horizontal scroll"
            else:
                pyautogui.scroll(step * 3, _pause=False)
                self.status = "Vertical scroll"
            return

        try:
            if horizontal:
                self.status = self.change_brightness(step)
            else:
                self.status = self.change_volume(step)
        except Exception as error:
            # Monitor and audio drivers expose different exception types.
            name = "Brightness" if horizontal else "Volume"
            self.status = f"{name} unavailable"
            print(f"{name}: {error}")

    def handle(self, pose, hand, width, height):
        if hand is None:
            self.reset()
            self.status = "Waiting for hand"
            return

        if pose is None:
            self.previous = None
            self.status = "Recognizing..."
            return

        if pose != Gest.FIST:
            self.release_drag()

        if pose not in (Gest.PINCH_MINOR, Gest.PINCH_MAJOR):
            self.pinch_kind = None

        if pose == Gest.V_GEST:
            self.armed = True
            self.move_cursor(hand)
            self.status = "Move | click ready"
            return

        if pose == Gest.FIST:
            self.armed = False
            if not self.dragging:
                pyautogui.mouseDown(button="left", _pause=False)
                self.dragging = True
            self.move_cursor(hand)
            self.status = "Dragging"
            return

        self.previous = None
        if pose in (Gest.PINCH_MINOR, Gest.PINCH_MAJOR):
            self.armed = False
            self.pinch(pose, hand, width, height)
        elif self.armed and pose in (Gest.MID, Gest.INDEX, Gest.TWO_FINGER_CLOSED):
            self.armed = False
            if pose == Gest.MID:
                pyautogui.click(_pause=False)
                self.status = "Left click"
            elif pose == Gest.INDEX:
                pyautogui.click(button="right", _pause=False)
                self.status = "Right click"
            else:
                pyautogui.doubleClick(interval=0.08, _pause=False)
                self.status = "Double click"
        elif pose == Gest.PALM:
            self.armed = False
            self.status = "Ready"


class GestureController:
    gc_mode = 0
    dom_hand = True  # Set False for left-hand pointer control.

    def __init__(self, camera_index=0):
        self.camera_index = camera_index

    def start(self):
        major = HandRecog(HLabel.MAJOR)
        minor = HandRecog(HLabel.MINOR)
        controller = Controller()
        cap = cv2.VideoCapture(self.camera_index)
        title = "Gesture Controller"
        paused = False
        failures = 0
        GestureController.gc_mode = 1

        try:
            if not cap.isOpened():
                raise RuntimeError(f"Cannot open camera {self.camera_index}")

            with mp_hands.Hands(
                max_num_hands=2,
                min_detection_confidence=0.65,
                min_tracking_confidence=0.65,
            ) as hands:
                while GestureController.gc_mode:
                    ok, frame = cap.read()
                    if not ok or frame is None:
                        controller.reset()
                        major.reset()
                        minor.reset()
                        failures += 1
                        if failures >= 10:
                            print("Camera stopped delivering frames.")
                            break
                        time.sleep(0.03)
                        continue

                    failures = 0
                    frame = cv2.flip(frame, 1)
                    height, width = frame.shape[:2]

                    if not paused:
                        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                        rgb.flags.writeable = False
                        result = hands.process(rgb)
                        detected = {}

                        for label, hand in zip(
                            result.multi_handedness or [],
                            result.multi_hand_landmarks or [],
                        ):
                            side = label.classification[0].label
                            detected[side] = hand
                            mp_drawing.draw_landmarks(
                                frame, hand, mp_hands.HAND_CONNECTIONS
                            )

                        dominant = "Right" if self.dom_hand else "Left"
                        other = "Left" if self.dom_hand else "Right"
                        main_hand = detected.get(dominant)
                        other_hand = detected.get(other)
                        main_pose = major.recognize(main_hand, width, height)
                        other_pose = minor.recognize(other_hand, width, height)

                        if other_pose == Gest.PINCH_MINOR:
                            controller.handle(other_pose, other_hand, width, height)
                        else:
                            controller.handle(main_pose, main_hand, width, height)

                    cv2.rectangle(frame, (0, 0), (width, 62), (34, 30, 26), -1)
                    cv2.putText(
                        frame, "Paused" if paused else controller.status,
                        (14, 25), cv2.FONT_HERSHEY_SIMPLEX, 0.65,
                        (130, 235, 185), 2, cv2.LINE_AA,
                    )
                    cv2.putText(
                        frame, "Space: pause / resume    Q / Esc / Enter: exit",
                        (14, 50), cv2.FONT_HERSHEY_SIMPLEX, 0.45,
                        (235, 235, 235), 1, cv2.LINE_AA,
                    )
                    cv2.imshow(title, frame)
                    key = cv2.waitKey(1) & 0xFF

                    if key in (ord("q"), 27, 13):
                        break
                    if key == ord(" "):
                        paused = not paused
                        controller.reset()
                        controller.status = "Ready"
                        major.reset()
                        minor.reset()
                    if cv2.getWindowProperty(title, cv2.WND_PROP_VISIBLE) < 1:
                        break

        except pyautogui.FailSafeException:
            print("Mouse corner emergency stop.")
        finally:
            try:
                controller.reset()
            finally:
                GestureController.gc_mode = 0
                cap.release()
                cv2.destroyAllWindows()


if __name__ == "__main__":
    GestureController().start()
