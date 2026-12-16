"""Start the API (port 8000) and the Streamlit UI (port 8501) together.   python run_all.py"""
import subprocess, sys, time, os, urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
env = {**os.environ, "PYTHONPATH": ROOT}
api = subprocess.Popen([sys.executable, "-m", "uvicorn", "backend.main:app", "--port", "8000"], cwd=ROOT, env=env)
for _ in range(60):                       # wait for the API (first start seeds the demo database)
    try:
        urllib.request.urlopen("http://127.0.0.1:8000/health", timeout=1); break
    except Exception:
        time.sleep(1)
ui = subprocess.Popen([sys.executable, "-m", "streamlit", "run", "frontend/app.py", "--server.port", "8501"], cwd=ROOT, env=env)
print("\nEpiDash running:  UI http://localhost:8501   |   API docs http://localhost:8000/docs   (Ctrl+C to stop)\n")
try:
    ui.wait()
except KeyboardInterrupt:
    pass
finally:
    for p in (ui, api):
        p.terminate()
