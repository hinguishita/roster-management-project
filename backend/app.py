"""Smart Roster backend server. Run with: python -m backend.app"""
from .roster.web import app


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
