from telethon import TelegramClient
import asyncio

async def main():
    async with TelegramClient('copier_session', 35181513, 'c4e6549276bc169e0f5022c37b6578a4') as client:
        async for dialog in client.iter_dialogs():
            print(f"NAME: {dialog.name} | ID: {dialog.id}")

asyncio.run(main())