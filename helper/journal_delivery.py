"""
══════════════════════════════════════════════════════════════
  TELEGRAM CSV REPORT SENDER
  
  Reads the trade journal CSV files from the current folder
  and sends them to a specific Telegram user.
══════════════════════════════════════════════════════════════
"""

import os
import sys
import asyncio
from telethon import TelegramClient
import config

# Fix Windows console encoding
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

# ┌─────────────────────────────────────────────────────────┐
# │  CHANGE THIS TO YOUR PERSONAL TELEGRAM USERNAME         │
# └─────────────────────────────────────────────────────────┘
# Example: "@YourUsername" or your raw numeric Chat ID
TARGET_USER = -5165115214

# The exact files you want to deliver
FILES_TO_SEND = [
    "trade_journal_jm.csv",
    "trade_journal_pf.csv",
    "trade_journal_pf_jem.csv"
]

async def send_reports():
    # We use a dedicated session name so it doesn't conflict with your copiers
    client = TelegramClient("report_sender_session", config.API_ID, config.API_HASH)
    
    # Start the client
    await client.start(phone=config.PHONE_NUMBER)
    print(f"Connected! Preparing to send reports to {TARGET_USER}...")

    # Loop through the files and send them
    files_sent = 0
    for filename in FILES_TO_SEND:
        filepath = os.path.join(os.getcwd(), filename)
        
        if os.path.exists(filepath):
            print(f"  -> Uploading {filename}...")
            await client.send_file(
                TARGET_USER, 
                filepath, 
                caption=f"📊 Latest Trade Journal: {filename}"
            )
            files_sent += 1
        else:
            print(f"  -> Skipped: {filename} does not exist yet.")

    await client.disconnect()
    print(f"Done! Successfully sent {files_sent} files.")

if __name__ == "__main__":
    print("═" * 55)
    print("  TELEGRAM REPORT SENDER")
    print("═" * 55)
    
    if TARGET_USER == "@YourUsernameHere":
        print("!! Please update TARGET_USER with your Telegram username.")
    else:
        asyncio.run(send_reports())