import os
import asyncio
from fastapi import FastAPI, HTTPException, Request, BackgroundTasks
from pydantic import BaseModel
from typing import Optional
from solver import solve_quiz
import sys

app = FastAPI()

# Expected secret, should be set in environment variables
EXPECTED_SECRET = os.getenv("QUIZ_SECRET", "my_secret_123")

class QuizRequest(BaseModel):
    email: str
    secret: str
    url: str

@app.post("/run")
async def run_quiz(request: QuizRequest, background_tasks: BackgroundTasks):
    print(f"Received request for {request.url}", flush=True)
    if request.secret != EXPECTED_SECRET:
        print("Invalid secret provided", flush=True)
        raise HTTPException(status_code=403, detail="Invalid secret")

    # Add the solving task to background tasks
    background_tasks.add_task(solve_quiz, request.url, request.email, request.secret)
    print("Task added to background", flush=True)

    return {"message": "Task received", "status": "processing"}

@app.get("/")
def read_root():
    return {"message": "Quiz Solver API is running"}
