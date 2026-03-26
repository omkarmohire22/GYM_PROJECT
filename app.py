import cv2
import mediapipe as mp
import numpy as np
from enum import Enum
from dataclasses import dataclass
from typing import Tuple
from collections import deque
import sqlite3
from datetime import datetime
import threading
import webbrowser
from flask import Flask, jsonify
from flask_socketio import SocketIO, emit
from flask_cors import CORS

# ==================== EXERCISE DETECTION ====================

class ExerciseType(Enum):
    PUSHUP = "Push-up"
    SQUAT = "Squat"
    SITUP = "Sit-up"
    PULLUP = "Pull-up"
    WALKING = "Walking"
    UNKNOWN = "Detecting..."

@dataclass
class ExerciseThresholds:
    name: str
    down_angle_min: float
    down_angle_max: float
    up_angle_min: float
    up_angle_max: float
    joint_points: Tuple[int, int, int]

# ==================== DATABASE ====================

def init_db():
    conn = sqlite3.connect('gym_tracker.db', check_same_thread=False)
    c = conn.cursor()
    
    c.execute('''CREATE TABLE IF NOT EXISTS sessions
                 (id INTEGER PRIMARY KEY AUTOINCREMENT,
                  start_time TIMESTAMP,
                  end_time TIMESTAMP,
                  total_duration INTEGER,
                  total_calories REAL)''')
    
    c.execute('''CREATE TABLE IF NOT EXISTS exercises
                 (id INTEGER PRIMARY KEY AUTOINCREMENT,
                  session_id INTEGER,
                  exercise_name TEXT,
                  rep_count INTEGER,
                  calories_burned REAL,
                  duration INTEGER,
                  timestamp TIMESTAMP,
                  FOREIGN KEY (session_id) REFERENCES sessions(id))''')
    
    conn.commit()
    conn.close()

init_db()

# ==================== FLASK APP ====================

app = Flask(__name__)
app.config['SECRET_KEY'] = 'gym_tracker'
CORS(app)
socketio = SocketIO(app, cors_allowed_origins="*", async_mode='threading')

# Global state
session_data = {
    'session_id': None,
    'start_time': None,
    'exercises': {},
    'current_exercise': None
}

EXERCISE_METS = {
    'Push-up': 8.0,
    'Squat': 5.0,
    'Sit-up': 8.0,
    'Pull-up': 8.0,
    'Walking': 3.5
}

def calculate_calories(exercise_name, reps, duration_minutes=1, weight_kg=70):
    met = EXERCISE_METS.get(exercise_name, 5.0)
    calories = met * weight_kg * (duration_minutes / 60) + reps * 0.5
    return round(calories, 2)

@app.route('/')
def index():
    return '''<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Gym Tracker Dashboard</title>
    <script src="https://cdn.socket.io/4.5.4/socket.io.min.js"></script>
    <style>
        * { margin: 0; padding: 0; box-sizing: border-box; }
        body {
            font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif;
            background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
            min-height: 100vh;
            padding: 20px;
            color: white;
        }
        .container { max-width: 1200px; margin: 0 auto; }
        .header { text-align: center; margin-bottom: 30px; }
        .header h1 { font-size: 2.5rem; margin-bottom: 10px; }
        .status { display: inline-block; padding: 8px 20px; border-radius: 20px; 
                  font-weight: bold; background: #10b981; }
        .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(250px, 1fr));
                gap: 20px; margin-bottom: 30px; }
        .card { background: white; color: #333; border-radius: 15px; padding: 25px;
                box-shadow: 0 10px 30px rgba(0,0,0,0.2); }
        .card-title { font-size: 1.2rem; font-weight: bold; margin-bottom: 15px; }
        .stat-number { font-size: 2.5rem; font-weight: bold; color: #667eea; }
        .stat-label { color: #666; font-size: 0.9rem; margin-top: 5px; }
        .exercise-list { display: flex; flex-direction: column; gap: 15px; }
        .exercise-item {
            background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
            padding: 15px; border-radius: 10px; color: white;
        }
        .exercise-item.current { animation: pulse 2s infinite; border: 3px solid #10b981; }
        @keyframes pulse { 0%, 100% { transform: scale(1); } 50% { transform: scale(1.02); } }
        .exercise-header { display: flex; justify-content: space-between; align-items: center;
                          margin-bottom: 10px; }
        .exercise-name { font-size: 1.2rem; font-weight: bold; }
        .exercise-badge { background: rgba(255,255,255,0.3); padding: 4px 12px;
                         border-radius: 15px; font-size: 0.8rem; }
        .exercise-stats { display: flex; gap: 20px; font-size: 0.9rem; }
        .exercise-stat { display: flex; flex-direction: column; }
        .exercise-stat-value { font-size: 1.5rem; font-weight: bold; }
        .empty-state { text-align: center; padding: 40px; color: #999; }
        .empty-icon { font-size: 4rem; margin-bottom: 20px; }
    </style>
</head>
<body>
    <div class="container">
        <div class="header">
            <h1>💪 Gym Posture Tracker</h1>
            <p class="status" id="status">🟢 System Active</p>
        </div>

        <div class="grid">
            <div class="card">
                <div class="card-title">🏃 Session Duration</div>
                <div class="stat-number" id="duration">0:00</div>
                <div class="stat-label">minutes</div>
            </div>
            <div class="card">
                <div class="card-title">🔥 Total Calories</div>
                <div class="stat-number" id="calories">0</div>
                <div class="stat-label">kcal burned</div>
            </div>
            <div class="card">
                <div class="card-title">💪 Total Reps</div>
                <div class="stat-number" id="reps">0</div>
                <div class="stat-label">across all exercises</div>
            </div>
        </div>

        <div class="card">
            <div class="card-title">📋 Active Exercises</div>
            <div id="exerciseList" class="exercise-list">
                <div class="empty-state">
                    <div class="empty-icon">🏋️</div>
                    <p>Start exercising in front of camera!</p>
                </div>
            </div>
        </div>
    </div>

    <script>
        const socket = io('http://localhost:5000');
        let startTime = Date.now();

        socket.on('exercise_update', (data) => {
            updateDisplay(data);
        });

        function updateDisplay(data) {
            const exercises = data.all_exercises || {};
            const currentEx = data.exercise_name;
            
            let totalReps = 0;
            let totalCals = 0;
            let html = '';

            for (const [name, stats] of Object.entries(exercises)) {
                totalReps += stats.count || 0;
                totalCals += stats.calories || 0;
                const isCurrent = name === currentEx;
                
                html += `
                    <div class="exercise-item ${isCurrent ? 'current' : ''}">
                        <div class="exercise-header">
                            <div class="exercise-name">${name}</div>
                            ${isCurrent ? '<div class="exercise-badge">● ACTIVE</div>' : ''}
                        </div>
                        <div class="exercise-stats">
                            <div class="exercise-stat">
                                <div class="exercise-stat-value">${stats.count || 0}</div>
                                <div>Reps</div>
                            </div>
                            <div class="exercise-stat">
                                <div class="exercise-stat-value">${(stats.calories || 0).toFixed(1)}</div>
                                <div>Calories</div>
                            </div>
                        </div>
                    </div>
                `;
            }

            if (html) document.getElementById('exerciseList').innerHTML = html;
            document.getElementById('reps').textContent = totalReps;
            document.getElementById('calories').textContent = totalCals.toFixed(1);
        }

        setInterval(() => {
            const elapsed = Math.floor((Date.now() - startTime) / 1000);
            const mins = Math.floor(elapsed / 60);
            const secs = elapsed % 60;
            document.getElementById('duration').textContent = 
                `${mins}:${secs.toString().padStart(2, '0')}`;
        }, 1000);
    </script>
</body>
</html>'''

# ==================== POSE ANALYZER ====================

class PoseAnalyzer:
    def __init__(self, socketio_instance):
        self.sio = socketio_instance
        self.mp_pose = mp.solutions.pose
        self.mp_draw = mp.solutions.drawing_utils
        self.pose = self.mp_pose.Pose(
            min_detection_confidence=0.5,
            min_tracking_confidence=0.5
        )
        
        self.exercises = {
            ExerciseType.PUSHUP: ExerciseThresholds("Push-up", 70, 100, 160, 180, (11, 13, 15)),
            ExerciseType.SQUAT: ExerciseThresholds("Squat", 70, 100, 160, 180, (23, 25, 27)),
            ExerciseType.SITUP: ExerciseThresholds("Sit-up", 160, 180, 30, 80, (11, 23, 25)),
            ExerciseType.PULLUP: ExerciseThresholds("Pull-up", 160, 180, 30, 80, (11, 13, 15)),
            ExerciseType.WALKING: ExerciseThresholds("Walking", 140, 180, 90, 140, (23, 25, 27))
        }
        
        self.counter = 0
        self.stage = None
        self.current_exercise = ExerciseType.UNKNOWN
        self.detection_buffer = deque(maxlen=30)
        self.switch_buffer = deque(maxlen=20)
        self.detection_locked = False
        self.frames_since_last_switch = 0
        self.min_frames_before_switch = 60
    
    def calculate_angle(self, a, b, c):
        a = np.array(a)
        b = np.array(b)
        c = np.array(c)
        radians = np.arctan2(c[1]-b[1], c[0]-b[0]) - np.arctan2(a[1]-b[1], a[0]-b[0])
        angle = np.abs(radians * 180.0 / np.pi)
        if angle > 180.0:
            angle = 360 - angle
        return angle
    
    def get_landmark_coords(self, landmarks, idx, width, height):
        landmark = landmarks[idx]
        return (landmark.x * width, landmark.y * height)
    
    def get_body_position(self, landmarks):
        shoulder_y = (landmarks[11].y + landmarks[12].y) / 2
        hip_y = (landmarks[23].y + landmarks[24].y) / 2
        ankle_y = (landmarks[27].y + landmarks[28].y) / 2
        
        if abs(shoulder_y - ankle_y) < 0.3:
            return "horizontal"
        elif shoulder_y < hip_y < ankle_y:
            return "standing"
        elif hip_y > shoulder_y:
            return "sitting"
        return "unknown"
    
    def detect_exercise(self, landmarks, width, height):
        body_position = self.get_body_position(landmarks)
        detected = ExerciseType.UNKNOWN
        
        left_elbow = self.calculate_angle(
            self.get_landmark_coords(landmarks, 11, width, height),
            self.get_landmark_coords(landmarks, 13, width, height),
            self.get_landmark_coords(landmarks, 15, width, height)
        )
        
        right_elbow = self.calculate_angle(
            self.get_landmark_coords(landmarks, 12, width, height),
            self.get_landmark_coords(landmarks, 14, width, height),
            self.get_landmark_coords(landmarks, 16, width, height)
        )
        
        left_knee = self.calculate_angle(
            self.get_landmark_coords(landmarks, 23, width, height),
            self.get_landmark_coords(landmarks, 25, width, height),
            self.get_landmark_coords(landmarks, 27, width, height)
        )
        
        right_knee = self.calculate_angle(
            self.get_landmark_coords(landmarks, 24, width, height),
            self.get_landmark_coords(landmarks, 26, width, height),
            self.get_landmark_coords(landmarks, 28, width, height)
        )
        
        torso = self.calculate_angle(
            self.get_landmark_coords(landmarks, 11, width, height),
            self.get_landmark_coords(landmarks, 23, width, height),
            self.get_landmark_coords(landmarks, 25, width, height)
        )
        
        knee_diff = abs(left_knee - right_knee)
        
        if body_position == "horizontal" and 60 <= left_elbow <= 180:
            detected = ExerciseType.PUSHUP
        elif body_position == "standing":
            if left_knee < 140 or right_knee < 140:
                detected = ExerciseType.SQUAT
            elif knee_diff > 15 and 140 <= min(left_knee, right_knee):
                detected = ExerciseType.WALKING
        elif body_position == "sitting":
            if 30 <= torso <= 160:
                detected = ExerciseType.SITUP
            elif left_elbow < 140 and right_elbow < 140:
                detected = ExerciseType.PULLUP
        
        return detected
    
    def update_exercise_detection(self, detected):
        if detected != ExerciseType.UNKNOWN:
            if not self.detection_locked:
                self.detection_buffer.append(detected)
                if len(self.detection_buffer) >= 15:
                    counts = {}
                    for ex in self.detection_buffer:
                        counts[ex] = counts.get(ex, 0) + 1
                    max_ex = max(counts, key=counts.get)
                    if counts[max_ex] > len(self.detection_buffer) * 0.7:
                        self.current_exercise = max_ex
                        self.counter = 0
                        self.stage = None
                        self.detection_locked = True
                        self.frames_since_last_switch = 0
                        print(f"\n🎯 Detected: {max_ex.value}")
                        
                        # Initialize in session data
                        if max_ex.value not in session_data['exercises']:
                            session_data['exercises'][max_ex.value] = {
                                'count': 0, 'calories': 0, 'duration': 0,
                                'start_time': datetime.now().isoformat()
                            }
            else:
                self.frames_since_last_switch += 1
                if self.frames_since_last_switch > self.min_frames_before_switch:
                    self.switch_buffer.append(detected)
                    if len(self.switch_buffer) >= 15:
                        counts = {}
                        for ex in self.switch_buffer:
                            counts[ex] = counts.get(ex, 0) + 1
                        max_ex = max(counts, key=counts.get)
                        if max_ex != self.current_exercise and counts[max_ex] > len(self.switch_buffer) * 0.8:
                            old_ex = self.current_exercise.value
                            old_count = self.counter
                            
                            self.current_exercise = max_ex
                            self.counter = 0
                            self.stage = None
                            self.frames_since_last_switch = 0
                            self.switch_buffer.clear()
                            print(f"\n🔄 Switch: {old_ex} ({old_count}) → {max_ex.value}")
                            
                            # Initialize new exercise
                            if max_ex.value not in session_data['exercises']:
                                session_data['exercises'][max_ex.value] = {
                                    'count': 0, 'calories': 0, 'duration': 0,
                                    'start_time': datetime.now().isoformat()
                                }
                else:
                    self.switch_buffer.clear()
    
    def evaluate_form(self, angle, config):
        feedback = "Good form"
        exercise = self.current_exercise
        
        if exercise in [ExerciseType.PUSHUP, ExerciseType.SQUAT]:
            if angle < config.down_angle_max and self.stage != 'down':
                self.stage = 'down'
                feedback = "Down"
            elif angle > config.up_angle_min and self.stage == 'down':
                self.stage = 'up'
                self.counter += 1
                feedback = "✓ Rep!"
        elif exercise == ExerciseType.SITUP:
            if angle > config.down_angle_min and self.stage != 'down':
                self.stage = 'down'
            elif angle < config.up_angle_max and self.stage == 'down':
                self.stage = 'up'
                self.counter += 1
                feedback = "✓ Rep!"
        elif exercise == ExerciseType.PULLUP:
            if angle > config.down_angle_min and self.stage != 'down':
                self.stage = 'down'
            elif angle < config.up_angle_max and self.stage == 'down':
                self.stage = 'up'
                self.counter += 1
                feedback = "✓ Rep!"
        elif exercise == ExerciseType.WALKING:
            if angle < config.up_angle_max and self.stage != 'step':
                self.stage = 'step'
                self.counter += 1
                feedback = "Step"
            elif angle > config.down_angle_min:
                self.stage = 'extended'
        
        return feedback
    
    def run(self):
        cap = cv2.VideoCapture(0)
        if not cap.isOpened():
            print("❌ Camera not accessible")
            return

        cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)

        print("\n" + "="*60)
        print("🎥 CAMERA STARTED - Dashboard at http://localhost:5000")
        print("="*60)
        print("• Position yourself in frame")
        print("• Start any exercise - auto-detection enabled")
        print("• Press 'q' to quit or Ctrl+C to stop")
        print("="*60 + "\n")

        try:
            while cap.isOpened():
                ret, frame = cap.read()
                if not ret:
                    break

                frame = cv2.flip(frame, 1)
                height, width, _ = frame.shape

                image = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                image.flags.writeable = False
                results = self.pose.process(image)
                image.flags.writeable = True
                image = cv2.cvtColor(image, cv2.COLOR_RGB2BGR)

                if results.pose_landmarks:
                    landmarks = results.pose_landmarks.landmark

                    detected = self.detect_exercise(landmarks, width, height)
                    self.update_exercise_detection(detected)

                    self.mp_draw.draw_landmarks(
                        image, results.pose_landmarks, self.mp_pose.POSE_CONNECTIONS,
                        self.mp_draw.DrawingSpec(color=(245,117,66), thickness=2, circle_radius=2),
                        self.mp_draw.DrawingSpec(color=(245,66,230), thickness=2, circle_radius=2)
                    )

                    if self.detection_locked:
                        config = self.exercises[self.current_exercise]
                        p1, p2, p3 = config.joint_points
                        point1 = self.get_landmark_coords(landmarks, p1, width, height)
                        point2 = self.get_landmark_coords(landmarks, p2, width, height)
                        point3 = self.get_landmark_coords(landmarks, p3, width, height)

                        angle = self.calculate_angle(point1, point2, point3)
                        feedback = self.evaluate_form(angle, config)

                        # Update session data
                        ex_name = self.current_exercise.value
                        if ex_name in session_data['exercises']:
                            session_data['exercises'][ex_name]['count'] = self.counter
                            duration_min = (datetime.now() - datetime.fromisoformat(
                                session_data['exercises'][ex_name]['start_time']
                            )).total_seconds() / 60
                            calories = calculate_calories(ex_name, self.counter, duration_min)
                            session_data['exercises'][ex_name]['calories'] = calories
                            session_data['current_exercise'] = ex_name

                            # Send to dashboard
                            self.sio.emit('exercise_update', {
                                'exercise_name': ex_name,
                                'rep_count': self.counter,
                                'all_exercises': session_data['exercises']
                            })

                        # Draw visualization
                        cv2.circle(image, (int(point2[0]), int(point2[1])), 10, (0, 255, 255), -1)
                        cv2.line(image, (int(point1[0]), int(point1[1])),
                                (int(point2[0]), int(point2[1])), (255, 255, 255), 3)
                        cv2.line(image, (int(point2[0]), int(point2[1])),
                                (int(point3[0]), int(point3[1])), (255, 255, 255), 3)

                        # Display info
                        cv2.rectangle(image, (0, 0), (500, 150), (0, 0, 0), -1)
                        cv2.putText(image, f'Exercise: {self.current_exercise.value}',
                                   (10, 35), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 255), 2)
                        cv2.putText(image, f'Count: {self.counter}',
                                   (10, 70), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2)
                        cv2.putText(image, f'Angle: {int(angle)}°',
                                   (10, 105), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 0), 2)
                        cv2.putText(image, feedback,
                                   (10, 140), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 255), 2)
                    else:
                        cv2.rectangle(image, (0, 0), (450, 70), (0, 0, 0), -1)
                        cv2.putText(image, f'Detecting: {detected.value}',
                                   (10, 35), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 0), 2)
                else:
                    cv2.rectangle(image, (0, 0), (400, 60), (0, 0, 0), -1)
                    cv2.putText(image, 'No person detected',
                               (10, 40), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 255), 2)

                cv2.imshow('Gym Posture Analyzer - Press Q to Quit', image)
                
                if cv2.waitKey(10) & 0xFF == ord('q'):
                    break
        except KeyboardInterrupt:
            print("\n⏹️  Interrupted by user")
        finally:
            cap.release()
            cv2.destroyAllWindows()
            print("Camera closed")


# ==================== MAIN ====================

def run_flask():
    socketio.run(app, debug=False, host='0.0.0.0', port=5000, use_reloader=False)

def main():
    print("\n🚀 Starting Gym Posture Tracker...")
    print("=" * 60)
    
    # Start Flask in background thread
    flask_thread = threading.Thread(target=run_flask, daemon=True)
    flask_thread.start()
    
    # Wait for Flask to start
    import time
    time.sleep(2)
    
    # Open browser
    print("🌐 Opening dashboard in browser...")
    webbrowser.open('http://localhost:5000')
    time.sleep(1)
    
    # Start camera
    analyzer = PoseAnalyzer(socketio)
    analyzer.run()

if __name__ == "__main__":
    main()