import logging
from pathlib import Path
import threading
import time

from modules import config, http, settings
from modules.database import db, FileWorkflow
from modules.jwt import authorized_request, is_cloudflare_block
from modules.jwt_quick import unauthorized_request
from modules.notify import notify_admin
from modules.utils import get_fw_date

logger = logging.getLogger(__name__)

PRESSREADER_BASE_URL = "https://ingress.pressreader.com/services/"
PRESSREADER_CDN_URL = "https://i.prcdn.co/img"

GET_PAGE_KEYS_ENDPOINT = "IssueInfo/GetPageKeys"
GET_ISSUE_INFO_ENDPOINT = "catalog/v2/publications/"

RETRY_DELAY = 5

def _download_image(issue_number: str, scale: int, page_number: int, key: str, image_path: Path) -> bytes | None:
    """Download a single page image"""
    if image_path.exists():
        logger.debug(f"Image for page {page_number} already exists at {image_path}, skipping download.")
        with open(image_path, "rb") as f:
            return f.read()

    url = PRESSREADER_CDN_URL
    current_scale = scale
    retries = 0
    
    min_scale = settings.min_scale()
    while current_scale >= min_scale:
        params = {
            "file": issue_number,
            "page": page_number,
            "scale": str(current_scale),
            "ticket": key,
        }

        while retries < config.MAX_RETRIES:
            try:
                logger.debug(f"GET {url}?{'&'.join(f'{k}={v}' for k,v in params.items())}")
                response = http.get(url, params=params, timeout=(config.REQUEST_TIMEOUT, config.REQUEST_TIMEOUT))
                
                if response.status_code == 500:
                    retries += 1
                    logger.warning(f"500 error for page {page_number}, retrying ({retries}/{config.MAX_RETRIES})...")
                    time.sleep(RETRY_DELAY)
                    continue
                    
                if is_cloudflare_block(response):
                    # Not a scale problem: every scale would be blocked the same way.
                    logger.error(f"Image download for page {page_number} blocked by Cloudflare (403)")
                    notify_admin(
                        "PressReader's image CDN is blocking downloads (Cloudflare 403). "
                        "Downloads stay blocked until this is resolved.",
                        dedupe_key="pressreader-cdn-cloudflare-block",
                    )
                    return None

                if response.status_code == 403:
                    current_scale -= config.SCALE_STEP
                    logger.warning(f"403 error for page {page_number}, retrying with lower scale: {current_scale}")
                    retries = 0
                    break
                    
                if not response.ok:
                    logger.error(f"Failed to download image for page {page_number}. Status code: {response.status_code}")
                    return None

                with open(image_path, "wb") as f:
                    f.write(response.content)
                    
                logger.debug(f"Downloaded page {page_number}")
                return response.content
                
            except Exception as e:
                logger.error(f"Exception downloading page {page_number}: {e}")
                retries += 1
                
        if retries >= config.MAX_RETRIES:
            logger.error(f"Max retries reached for page {page_number} (500 error)")
            return None
    
    logger.error(f"403 error for page {page_number}, minimum scale reached")
    return None


_page_keys_lock = threading.Lock()
_page_keys_failures = 0


def _record_page_keys_result(ok: bool, reason: str = "") -> None:
    """Track consecutive get_page_keys failures and alert the admin when they persist.

    These failures are swallowed (the downloader just retries), so without this
    a permanently broken login/JWT flow would never surface.
    """
    global _page_keys_failures
    with _page_keys_lock:
        if ok:
            _page_keys_failures = 0
            return
        _page_keys_failures += 1
        count = _page_keys_failures
    if count >= config.PAGE_KEYS_FAILURE_ALERT_THRESHOLD:
        notify_admin(
            f"Fetching issue page keys has failed {count} times in a row "
            f"(last error: {reason[:300]}). The login/JWT flow may be broken or "
            "PressReader is unavailable; downloads are blocked until this is resolved.",
            dedupe_key="page-keys-failing",
        )


def _token_is_entitled(jwt: str) -> bool | None:
    """Can this JWT fetch page keys of the most recent issue we already uploaded?

    False means PressReader refuses the session itself (e.g. expired library card), as opposed
    to refusing one particular issue. None means we can't tell.
    """
    try:
        db.connect(reuse_if_open=True)
        fw = (FileWorkflow.select()
              .where(FileWorkflow.uploaded == True)
              .order_by(FileWorkflow.updated_at.desc())
              .first())
        db.close()
        if fw is None:
            return None
        response = http.get(
            PRESSREADER_BASE_URL + GET_PAGE_KEYS_ENDPOINT,
            headers={"Authorization": f"Bearer {jwt}"},
            params={"issue": str(fw.key), "pageNumber": "0", "preview": "false"},
            timeout=(config.REQUEST_TIMEOUT, config.REQUEST_TIMEOUT),
        )
        if response.status_code == 403:
            return False
        return True if response.ok else None
    except Exception as e:
        logger.warning(f"Entitlement check failed: {e}")
        return None


def get_page_keys(issue_key: str) -> tuple[list[dict[str,str]], int]:
    """Get page keys for an issue"""
    url = PRESSREADER_BASE_URL + GET_PAGE_KEYS_ENDPOINT
    params = {
        "issue": issue_key,
        "pageNumber": "0",
        "preview": "false"
    }
    
    try:
        response = authorized_request(url, params, entitlement_check=_token_is_entitled)
            
        if not response.ok:
            logger.error(f"Error in request: {response.status_code}")
            # 404 means the issue doesn't exist, not that the service is broken.
            if response.status_code != 404:
                _record_page_keys_result(False, f"HTTP {response.status_code}")
            return [], response.status_code

        _record_page_keys_result(True)
        response_data = response.json()
        page_keys = response_data.get("PageKeys", [])
        if not page_keys:
            logger.warning("No pages reported by API.")
            return [], 500
        return page_keys, 200
        
    except Exception as e:
        logger.error(f"Exception getting page keys: {e}")
        _record_page_keys_result(False, str(e).splitlines()[0] if str(e) else type(e).__name__)
        return [], 500

def get_issue_info(issue_id: str) -> dict | None:
    """Get issue info for a publication"""
    url = PRESSREADER_BASE_URL + GET_ISSUE_INFO_ENDPOINT + issue_id
    params = {}

    try:
        logger.debug(f"Getting issue info for issue ID {issue_id}")
        response = unauthorized_request(url, params)

        if not response.ok:
            logger.error(f"Error in request: {response.status_code}")
            return None

        return response.json()
    except Exception as e:
        logger.error(f"Exception getting issue info: {e}")
        return None
    #

def download_issue(name: str, key: str, max_scale: int, page_keys: list[dict[str,str]], path: Path) -> list[bytes]:
    """Download all page images for a given issue.

    Args:
        name: Human-friendly publication name (used for logs only).
        key: Issue key from FileWorkflow.
        max_scale: Preferred scale (will step down on 403).
        page_keys: List of page key dictionaries as returned by get_page_keys().
        path: Path to save images to.

    Returns:
        List of bytes objects containing image bytes for each successfully downloaded page.
    """

    images: list[bytes] = []

    l = len(page_keys)
    logging.debug(f"Issue has {l} pages.")

    if l <= 1:
        logger.warning("Issue has less than 2 pages.")
        return []

    page_keys = sorted(page_keys, key=lambda x: x.get("PageNumber", 0))

    for index, page in enumerate(page_keys):
        page_number = int(page.get("PageNumber") or index + 1)
        page_key = page.get("Key")
        if page_key is None:
            logger.warning(f"Skipping page {page_number} with missing Key.")
            continue

        image_path = path / f"{page_number}.jpg"
        img_bytes = _download_image(key, max_scale, page_number, page_key, image_path)
        if img_bytes:
            images.append(img_bytes)
        else:
            logger.warning(f"Failed to download page {page_number}.")
            return []

    logger.info(f"Got {len(images)}/{len(page_keys)} pages for {name} ({get_fw_date(key)}).")
    return images
