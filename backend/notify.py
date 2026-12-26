"""Notifications: always shown on the website, and also sent by email.

Until the email settings are in .env, emails are saved as files in
backend/outbox instead of being sent, so we can test without an email account.
"""

import json
import smtplib
import time
from concurrent.futures import ThreadPoolExecutor
from email.message import EmailMessage

from config import FOLDER, get_setting

# Emails go out in the background, so a slow email server never slows the site.
mailer = ThreadPoolExecutor(max_workers=1)


def notify(db, user_id, kind, text, page):
    """kind is one of the switches in Settings: price, restock, payment, delivery."""
    db.news_for.add(user_id)  # even if the message is switched off, something changed
    user = db.execute("SELECT email, settings FROM users WHERE id = %s", (user_id,)).fetchone()
    if not json.loads(user["settings"])["notify"].get(kind, True):
        return
    db.execute(
        "INSERT INTO notifications (user_id, text, page, created_at) VALUES (%s, %s, %s, %s)",
        (user_id, text, page, time.time()),
    )
    mailer.submit(send_email, user["email"], text, page)


def send_email(address, text, page):
    try:
        sender = get_setting("EMAIL_ADDRESS")
        link = f"{get_setting('SITE_URL', 'http://localhost:5173')}/#{page.lower()}"

        message = EmailMessage()
        # The news goes in the subject, so it shows in the phone's notification.
        message["Subject"] = " ".join(text.split())[:120]
        message["From"] = f"Shopping assistant <{sender or 'assistant@example.com'}>"
        message["To"] = address
        message.set_content(f"{text}\n\nSee it here: {link}\n\nYou can turn these emails off in Settings.")

        if not sender:
            outbox = FOLDER / "outbox"
            outbox.mkdir(exist_ok=True)
            (outbox / f"{time.time_ns()}.eml").write_bytes(bytes(message))
            return
        with smtplib.SMTP("smtp.gmail.com", 587, timeout=20) as server:
            server.starttls()  # encrypts the connection
            server.login(sender, get_setting("EMAIL_APP_PASSWORD", ""))
            server.send_message(message)
    except Exception as error:
        print(f"Email not sent: {type(error).__name__}")
