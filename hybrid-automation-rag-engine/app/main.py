import os
from fastapi import FastAPI
from openai import OpenAI
from app.cache_queue import CacheQueue
from app.router import AutomationTask, route_task

app = FastAPI(
    title="Hybrid Automation & RAG Engine",
    version="1.0.0",
    description="Deterministic-first automation & Qdrant RAG service.",
)


class OpenAIClassifier:
    def __init__(self):
        self.client = OpenAI(api_key=os.getenv("OPENAI_API_KEY", ""))

    def classify(self, text: str) -> dict:
        resp = self.client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[
                {"role": "system", "content": "Return JSON with category and urgency (low|med|high)."},
                {"role": "user", "content": text},
            ],
            response_format={"type": "json_object"},
        )
        return {"raw": resp.choices[0].message.content}


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/automate")
def automate(task: AutomationTask):
    cache = CacheQueue()
    llm = OpenAIClassifier()
    return route_task(task, cache=cache, llm=llm)
