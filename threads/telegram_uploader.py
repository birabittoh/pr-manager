import logging
import time
import threading
from pathlib import Path
from datetime import datetime
import asyncio

from modules import config, settings
from modules.database import Publication, db, FileWorkflow
from modules.utils import get_caption, split_filename, thumbnail_suffix
from modules.telegram import get_telegram_credentials, create_telegram_client

from telethon import TelegramClient

logger = logging.getLogger(__name__)

UPLOADER_DELAY = 30

class TelegramUploaderThread(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True, name="TelegramUploaderThread")
        self.ocr_folder = config.OCR_FOLDER
        self.done_folder = config.DONE_FOLDER
        self.delete_after_done = config.DELETE_AFTER_DONE
        self.status = "waiting"
        self.last_heartbeat = time.monotonic()

        self.client: TelegramClient | None = None
        self._client_creds: tuple | None = None
        self.loop = asyncio.new_event_loop()
        
    @property
    def channel(self):
        """Read at use time so a channel changed in Settings applies immediately."""
        return get_telegram_credentials()[2]

    def _drop_client_if_credentials_changed(self):
        """The client is built from api_id/api_hash: reconnect when they change in Settings."""
        if self.client is None:
            return
        current = (settings.telegram_api_id(), settings.telegram_api_hash())
        if current == self._client_creds:
            return
        logger.info("Telegram API credentials changed, reconnecting uploader client")
        try:
            self.loop.run_until_complete(self.client.disconnect())
        except Exception as e:
            logger.warning(f"Error disconnecting Telegram client: {e}")
        self.client = None

    def setup_client(self):
        """Setup Telegram client without interactive prompts.
        The session must be created beforehand using the telegram_login.py helper.
        """
        async def async_setup():
            try:
                client = await create_telegram_client()
                logger.info("Telegram uploader client connected")
                return client
            except Exception as e:
                logger.error(f"Failed to setup Telegram client: {e}")
                raise

        try:
            self._client_creds = (settings.telegram_api_id(), settings.telegram_api_hash())
            self.client = self.loop.run_until_complete(async_setup())
            if self.client is None:
                return False
            return True
        except Exception as e:
            logger.error(f"Failed to setup Telegram client: {e}")
            return False

    async def async_upload(self, pdf_file: Path, display_name: str):
        if self.client is None:
            raise RuntimeError("Telegram client is not initialized")

        caption = get_caption(pdf_file, display_name)
        thumbnail_path = pdf_file.with_suffix(thumbnail_suffix)
        
        if thumbnail_path.exists():
            _ = await self.client.send_file(
                self.channel,
                str(thumbnail_path),
                silent=True,
            )
        else:
            logger.warning(f"No thumbnail found for {pdf_file.name}")

        return await self.client.send_file(
            self.channel,
            str(pdf_file),
            caption=caption
        )
    
    def upload_file(self, pdf_file: Path):
        """Upload a single PDF file to Telegram"""
        try:
            publication_name, date_str = split_filename(pdf_file)
            
            # Check if already uploaded
            db.connect(reuse_if_open=True)
            workflow = FileWorkflow.get_or_none(
                FileWorkflow.publication_name == publication_name,
                FileWorkflow.key.contains(date_str),
                FileWorkflow.paused == False
            )
            publication = Publication.get_or_none(Publication.name == publication_name)
            db.close()
            
            if workflow and workflow.uploaded:
                logger.debug(f"File {pdf_file.name} already uploaded")
                pdf_file.unlink(missing_ok=True)
                return
            
            if workflow and not workflow.ocr_processed:
                logger.warning(f"File {pdf_file.name} not OCR processed yet; skipping upload.")
                return

            display_name = publication.display_name if publication and publication.display_name else ""
            
            logger.info(f"Uploading {pdf_file.name} to Telegram")
            result = self.loop.run_until_complete(self.async_upload(pdf_file, str(display_name)))
            
            if not result.id:
                logger.error(f"Failed to upload {pdf_file.name}: no message ID returned")
                return

            # Delete thumbnail
            thumbnail_path = pdf_file.with_suffix(thumbnail_suffix)
            thumbnail_path.unlink(missing_ok=True)

            # Update database
            if workflow:
                db.connect(reuse_if_open=True)
                workflow.uploaded = True
                workflow.channel_id = self.channel
                workflow.message_id = result.id
                workflow.updated_at = datetime.now()
                workflow.save()

                if publication:
                    publication.last_finished = date_str
                    publication.save()
                db.close()
            
            logger.info(f"Successfully uploaded {pdf_file.name}")
            
            if self.delete_after_done:
                pdf_file.unlink(missing_ok=True)
            else:
                done_path = self.done_folder / pdf_file.name
                pdf_file.rename(done_path)
            
        except Exception as e:
            logger.error(f"Error uploading {pdf_file.name}: {e}")
    
    def run(self):
        logger.info("Telegram uploader thread running")

        try:
            while True:
                try:
                    self.last_heartbeat = time.monotonic()
                    self._drop_client_if_credentials_changed()
                    # (Re-)connect client if not already connected
                    if self.client is None:
                        if not self.setup_client():
                            logger.error("Failed to setup Telegram client, retrying after delay")
                            time.sleep(UPLOADER_DELAY)
                            continue

                    self.status = "running"
                    # Find all PDF files (not .temp.pdf)
                    pdf_files = [f for f in self.ocr_folder.glob("*.pdf") if not f.name.endswith(".temp.pdf")]

                    for pdf_file in pdf_files:
                        self.last_heartbeat = time.monotonic()
                        self.upload_file(pdf_file)

                except Exception as e:
                    logger.error(f"Error in Telegram uploader thread: {e}")
                finally:
                    self.status = "waiting"

                time.sleep(UPLOADER_DELAY)
        finally:
            try:
                self.loop.close()
            except Exception:
                pass
