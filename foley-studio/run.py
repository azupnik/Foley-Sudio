"""Uruchomienie: python run.py  (potem otwórz http://127.0.0.1:8000)"""
import uvicorn

from app import config

if __name__ == "__main__":
    uvicorn.run("app.main:app", host=config.HOST, port=config.PORT, reload=False)
