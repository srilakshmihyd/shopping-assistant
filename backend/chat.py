"""The help chat's addresses for the website. The thinking is in agent.py."""

import asyncio
import json
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

import agent
import agent_metrics
import cases
import memory
import news
import steps
import uploads
from accounts import require_user
from db import database, reading
from evidence import MAX_BYTES, MAX_FILES
from limits import DAY, HOUR, MINUTE, allow, stop

router = APIRouter(prefix="/api")

MOST_SECONDS = 45  # for one answer. Nobody waits longer than that in a chat
CAN_ADD = ("open", "waiting")
HELLO = "Hi! Is something wrong with a payment? Tell me the merchant, the date and the amount."


@router.get("/chat")
def show_chat(user=Depends(require_user)):
    chat = find_chat(user["id"])
    dispute = chat and memory.open_dispute_of_chat(user["id"], chat["id"])
    return {
        "messages": [{"from": "assistant", "text": HELLO}] + (chat["messages"] if chat else []),
        "waitingFor": waiting_for(chat, dispute),
        # First the payment, then the receipt. After a decision, there is nothing to add.
        "canUpload": bool(dispute and dispute["status"] in CAN_ADD and not chat["checking"] and uploads.switched_on()),
    }


def waiting_for(chat, dispute):
    """While this has a text, the page asks again every few seconds."""
    if chat and chat["checking"]:
        return "Checking your files…"
    return "Sending your refund…" if dispute and dispute["status"] == "approved" else None


class Message(BaseModel):
    text: str = Field(min_length=1, max_length=1000)


@router.post("/chat")
async def send_message(message: Message, request: Request, user=Depends(require_user)):
    """The answer in one piece. Or, for a page that asks for "text/event-stream": first the steps, live, and then the answer."""
    who = f"user {user['id']}"
    if not await asyncio.to_thread(allow, "chat", who, 15, MINUTE):
        stop("That was a lot of messages. Please wait a minute.", MINUTE)
    if not await asyncio.to_thread(allow, "chat", who, 200, DAY):
        stop("You have sent a lot of messages today. Please come back tomorrow.", DAY)
    if "text/event-stream" not in request.headers.get("accept", ""):
        return await answer(message, user)
    shown = steps.listen()
    # A task of its own: when the customer closes the page, the agent still finishes, and the answer is in the chat later.
    work = asyncio.create_task(answer(message, user))
    unfinished.add(work)
    work.add_done_callback(unfinished.discard)
    work.add_done_callback(lambda _: shown.put_nowait(None))
    return StreamingResponse(live(shown, work, user["id"]), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


unfinished = set()  # Python may throw away a task that nobody holds


async def live(shown, work, user_id):
    """Server-sent events: {"step": ...} again and again, then {"answer": ...} or {"problem": ...}."""
    event = lambda data: f"data: {json.dumps(data)}\n\n"
    try:
        while (step := await shown.get()) is not None:
            yield event({"step": step})
    finally:
        if not work.done():  # the line broke. When the answer is ready, the page hears about it in the usual way
            work.add_done_callback(lambda _: asyncio.get_running_loop().run_in_executor(None, news.tell, [user_id]))
    try:
        yield event({"answer": work.result()})
    except HTTPException as problem:
        yield event({"problem": problem.detail})
    except Exception as error:
        print(f"Chat: {type(error).__name__}", flush=True)
        yield event({"problem": "I could not read your message just now. Please send it again."})


async def answer(message, user):
    chat = await asyncio.to_thread(find_chat, user["id"]) or await asyncio.to_thread(new_chat, user["id"])
    start = time.time()
    try:
        with agent_metrics.CHATS.track_inprogress():
            async with asyncio.timeout(MOST_SECONDS):
                reply = await agent.reply_to(user["id"], chat["id"], chat["messages"], message.text)
    except TimeoutError:
        agent_metrics.ANSWERS.labels("research", "too_slow").inc()
        print("Chat: too slow", flush=True)
        raise HTTPException(504, "This takes too long just now. Please send your message again in a minute.")
    except Exception as error:  # a model or the database didn't answer, or not in the right form
        # The message is not saved, so sending it again is a new try.
        agent_metrics.ANSWERS.labels("research", "error").inc()
        print(f"Chat: {type(error).__name__}", flush=True)
        raise HTTPException(502, "I could not read your message just now. Please send it again.")
    finally:
        agent_metrics.ANSWER_SECONDS.observe(time.time() - start)
    agent_metrics.ANSWERS.labels(reply["way"], reply["result"]).inc()
    await asyncio.to_thread(save, chat["id"], message.text, reply)
    return {"messages": [{"from": "assistant", "text": reply["text"], "choices": reply["choices"]}]}


@router.post("/chat/files")
async def send_files(request: Request, user=Depends(require_user)):
    """Up to 4 receipts. We look at the size first, before we accept any of it."""
    if int(request.headers.get("content-length") or 10**12) > MAX_FILES * MAX_BYTES + 100_000:
        raise HTTPException(413, "That is too much. Please send up to 4 files of 10 MB.")
    chat = await asyncio.to_thread(find_chat, user["id"])
    dispute = chat and await asyncio.to_thread(memory.open_dispute_of_chat, user["id"], chat["id"])
    if not uploads.switched_on() or not dispute or dispute["status"] not in CAN_ADD:
        raise HTTPException(409, "First tell me which payment it is about.")
    if chat["checking"]:
        raise HTTPException(409, "I'm still checking your last files. Please wait a moment.")
    if not await asyncio.to_thread(allow, "upload", f"user {user['id']}", 10, HOUR):
        stop("That was a lot of files. Please try again in an hour.", HOUR)
    async with request.form(max_files=MAX_FILES + 1, max_fields=0) as form:
        files = form.getlist("files")
        if not 1 <= len(files) <= MAX_FILES:
            raise HTTPException(400, "Please choose 1 to 4 files.")
        if any(file.size > MAX_BYTES for file in files):
            raise HTTPException(413, "One of your files is bigger than 10 MB.")
        try:
            saved = await asyncio.to_thread(
                uploads.receive, user["id"], chat["id"], dispute["id"], [(file.filename, file.file) for file in files]
            )
        except Exception as error:
            print(f"Upload not saved: {type(error).__name__}", flush=True)
            raise HTTPException(502, "I could not save your files. Please try again.")
    if not saved:
        raise HTTPException(409, "I'm still checking your last files. Please wait a moment.")
    return {}


@router.post("/chat/new")
def start_again(user=Depends(require_user)):
    new_chat(user["id"])
    return {}


# The database


def find_chat(user_id):
    """The customer's newest chat."""
    with reading() as db:
        chat = db.execute("SELECT id FROM chats WHERE user_id = %s ORDER BY id DESC LIMIT 1", (user_id,)).fetchone()
        if not chat:
            return None
        messages = db.execute(
            "SELECT sender AS \"from\", text, choices FROM chat_messages WHERE chat_id = %s ORDER BY id DESC LIMIT 100", (chat["id"],)
        ).fetchall()
        for message in messages:
            message["choices"] = json.loads(message["choices"] or "[]")
        checking = uploads.is_checking(db, chat["id"])
    return {"id": chat["id"], "messages": messages[::-1], "checking": checking}


def new_chat(user_id):
    with database() as db:
        chat = db.execute("INSERT INTO chats (user_id, facts, created_at) VALUES (%s, '{}', %s) RETURNING id", (user_id, time.time())).fetchone()
    return {"id": chat["id"], "messages": [], "checking": False}


def save(chat_id, said, reply):
    with database() as db:
        uploads.add_message(db, chat_id, "user", said)
        cases.say(db, chat_id, reply["text"], reply["choices"])
