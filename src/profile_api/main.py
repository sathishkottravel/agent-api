# pip install fastapi uvicorn   ·   uvicorn main:app --port 8000
import asyncio, json, uuid
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse

app = FastAPI()
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:4200"],
                   allow_methods=["GET", "POST"], allow_headers=["Content-Type", "Accept"])
sources: dict[str, dict] = {}

@app.post("/sources", status_code=202)
async def ingest(body: dict):
    source_id = f"src_{uuid.uuid4().hex[:8]}"
    sources[source_id] = {"sourceId": source_id, "status": "ready", "url": body["url"]}  # fetch + index here
    return {"sourceId": source_id, "status": "ready"}

@app.get("/sources/{source_id}")
async def status(source_id: str):
    return sources.get(source_id, {"sourceId": source_id, "status": "failed", "error": "unknown source"})

def sse(event: dict) -> str:
    return f"data: {json.dumps(event)}\n\n"

@app.post("/chat")
async def chat(body: dict, request: Request):
    async def events():
        known = [s for s in body["sourceIds"] if s in sources]
        if len(known) != len(body["sourceIds"]):
            yield sse({"type": "error", "code": "source_unavailable", "retryable": True}); return
        yield sse({"type": "tool-start", "toolCallId": "t1", "name": "search_profile", "label": "Reading the profile"})
        yield sse({"type": "tool-end", "toolCallId": "t1", "status": "ok"})
        for word in "Replace this loop with your model's streamed output.".split(" "):  # LLM call goes here
            if await request.is_disconnected():
                return
            yield sse({"type": "text-delta", "delta": word + " "})
            await asyncio.sleep(0.05)
        for source_id in known:
            yield sse({"type": "citation", "citation": {"sourceId": source_id, "title": sources[source_id]["url"]}})
        yield sse({"type": "done", "finishReason": "stop"})

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})