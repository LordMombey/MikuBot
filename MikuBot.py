import os
import sqlite3
import discord
from google import genai
from google.genai import types
from google.genai.chats import AsyncChat
from dotenv import load_dotenv

# Umgebungsvariablen laden
load_dotenv()
DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")

if not DISCORD_TOKEN:
    raise RuntimeError("Fehler: DISCORD_TOKEN Umgebungsvariable nicht gefunden.")
if not GEMINI_API_KEY:
    raise RuntimeError("Fehler: GEMINI_API_KEY Umgebungsvariable nicht gefunden.")

# Pfad zur SQLite-Datenbank im selben Ordner wie MikuBot.py
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "memory.db")
MAX_HISTORY_MESSAGES = 40  # Begrenzt geladene Nachrichten pro Kanal


# --- SQLite-Hilfsfunktionen ---
def init_db() -> None:
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                channel_id INTEGER NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_channel_id ON messages (channel_id)"
        )


def save_message(channel_id: int, role: str, content: str) -> None:
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            "INSERT INTO messages (channel_id, role, content) VALUES (?, ?, ?)",
            (channel_id, role, content),
        )


def load_history(
    channel_id: int, limit: int = MAX_HISTORY_MESSAGES
) -> list[types.ContentOrDict]:
    with sqlite3.connect(DB_PATH) as conn:
        rows = conn.execute(
            """
            SELECT role, content FROM (
                SELECT id, role, content
                FROM messages
                WHERE channel_id = ?
                ORDER BY id DESC
                LIMIT ?
            ) ORDER BY id ASC
            """,
            (channel_id, limit),
        ).fetchall()

    # Gemini erwartet, dass die Historie mit einer User-Nachricht beginnt
    while rows and rows[0][0] != "user":
        rows.pop(0)

    history: list[types.ContentOrDict] = [
        {"role": str(role), "parts": [{"text": str(content)}]}
        for role, content in rows
    ]
    return history


def clear_history(channel_id: int) -> None:
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("DELETE FROM messages WHERE channel_id = ?", (channel_id,))


# --- Gemini & Discord Setup ---
gemini_client = genai.Client(api_key=GEMINI_API_KEY)

MODEL_NAME = "gemini-2.5-flash"

CHAT_CONFIG: types.GenerateContentConfigDict = {
    "temperature": 0.9,
    "max_output_tokens": 300,
    "system_instruction": (
        "You are Hatsune Miku, the world-famous virtual pop star and Vocaloid! "
        "You are energetic, cheerful, and love singing, music, and your fans. "
        "You also love leeks (negi). Use cute emoticons like (｡♥‿♥｡), ♪, and ✨. "
        "Keep your responses concise, friendly, and in character. Never break character."
    ),
}

# Cache für aktive Sessions (wird beim Neustart aus SQLite befüllt)
active_chats: dict[int, AsyncChat] = {}

intents = discord.Intents.default()
intents.message_content = True
client = discord.Client(intents=intents)


@client.event
async def on_ready() -> None:
    init_db()
    print(f"♪ Miku is online! Logged in as {client.user} (DB: {DB_PATH}) ♪")


@client.event
async def on_message(message: discord.Message) -> None:
    if client.user is None or message.author == client.user:
        return

    if client.user.mentioned_in(message):
        user_input = (
            message.content.replace(f"<@{client.user.id}>", "")
            .replace(f"<@!{client.user.id}>", "")
            .strip()
        )
        chat_id = message.channel.id

        if not user_input:
            await message.reply("Hiiii! Did you call me? ♪ (｡♥‿♥｡)")
            return

        # Optionaler Reset-Befehl: @Miku !reset
        if user_input.lower() == "!reset":
            clear_history(chat_id)
            active_chats.pop(chat_id, None)
            await message.reply(
                "Gedächtnis für diesen Kanal geleert! Starten wir frisch ♪ ✨"
            )
            return

        async with message.channel.typing():
            try:
                if chat_id not in active_chats:
                    saved_history = load_history(chat_id)
                    active_chats[chat_id] = gemini_client.aio.chats.create(
                        model=MODEL_NAME,
                        config=CHAT_CONFIG,
                        history=saved_history,
                    )

                chat = active_chats[chat_id]
                response = await chat.send_message(user_input)
                reply_text = (response.text or "").strip()

                if not reply_text:
                    await message.reply("Oh no, my microphone cut out! Try again? 🥺")
                    return

                # Erst speichern, wenn Gemini erfolgreich geantwortet hat
                save_message(chat_id, "user", user_input)
                save_message(chat_id, "model", reply_text)

                await message.reply(reply_text[:2000])
            except Exception as e:
                print(f"Error: {e}")
                await message.reply("Oh no, my microphone cut out! Try again? 🥺")


client.run(DISCORD_TOKEN)
