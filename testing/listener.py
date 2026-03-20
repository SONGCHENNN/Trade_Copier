"""
══════════════════════════════════════════════════════════════
  TELEGRAM LISTENER — TEST MODE
  Connects to your Telegram account and prints messages
  from a specific group (or all groups).
══════════════════════════════════════════════════════════════

SETUP:
  1. pip install telethon
  2. Get API credentials from https://my.telegram.org
  3. Fill in the 3 fields below
  4. Run: python telegram_listener_test.py
  5. First run: enter your phone number + verification code
  
══════════════════════════════════════════════════════════════
"""

import asyncio
from telethon import TelegramClient, events
from datetime import datetime

# ══════════════════════════════════════════════════════════════
# FILL THESE IN
# ══════════════════════════════════════════════════════════════
API_ID = 35181513                        # Your api_id (integer)
API_HASH = 'c4e6549276bc169e0f5022c37b6578a4'    # Your api_hash (string)
PHONE_NUMBER = "+6588061758"           # Your phone number

# Leave empty "" to listen to ALL groups/channels
# Or set to a specific group: "CallistoFX" or a chat ID like -1001234567890
MONITOR_GROUP = "Verity Trading"

# ══════════════════════════════════════════════════════════════


async def main():
    print("═══════════════════════════════════════════")
    print("  TELEGRAM LISTENER — TEST MODE")
    print("═══════════════════════════════════════════")
    print()

    # --- Connect ---
    client = TelegramClient("test_session", API_ID, API_HASH)
    await client.start(phone=PHONE_NUMBER)
    print("✅ Connected to Telegram!\n")

    # --- List all your groups/channels ---
    print("YOUR GROUPS & CHANNELS:")
    print("─" * 60)
    async for dialog in client.iter_dialogs():
        if dialog.is_group or dialog.is_channel:
            print(f"  📌 {dialog.name}")
            print(f"     ID: {dialog.id}")
            print(f"     Type: {'Channel' if dialog.is_channel else 'Group'}")
            print()
    print("─" * 60)
    print()

    # --- Set up listener ---
    if MONITOR_GROUP:
        print(f"🔊 Listening to: {MONITOR_GROUP}")
        listen_target = MONITOR_GROUP
    else:
        print("🔊 Listening to: ALL groups & channels")
        listen_target = None

    print("   New messages will appear below.")
    print("   Press Ctrl+C to stop.\n")
    print("═══════════════════════════════════════════\n")

    @client.on(events.NewMessage(chats=listen_target))
    async def handler(event):
        # Get sender info
        sender = await event.get_sender()
        sender_name = getattr(sender, 'first_name', '') or ''
        if hasattr(sender, 'last_name') and sender.last_name:
            sender_name += f" {sender.last_name}"
        if hasattr(sender, 'title') and sender.title:
            sender_name = sender.title

        # Get chat info
        chat = await event.get_chat()
        chat_name = getattr(chat, 'title', 'Unknown')
        chat_id = event.chat_id

        # Timestamp
        now = datetime.now().strftime("%H:%M:%S")

        # Print the message
        print(f"[{now}] 💬 {chat_name} (ID: {chat_id})")
        print(f"   From: {sender_name}")
        if event.message.text:
            print(f"   Text: {event.message.text}")
        if event.message.media:
            print(f"   📎 Has media attachment")
        print()

    # Keep running
    try:
        await client.run_until_disconnected()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":

        asyncio.run(main())