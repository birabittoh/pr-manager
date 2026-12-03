import datetime
import sys
import time
import weakref
import logging
import json
from threading import Lock

from playwright.sync_api import Page, Response, TimeoutError, sync_playwright
import requests

from modules import config, settings
from modules.notify import notify_admin

logger = logging.getLogger(__name__)

HEADLESS = config.HEADLESS

_jwt_file = config.JWT_TOKEN
_jwt_cache = None
_jwt_lock = Lock()
# After a failed login, don't launch the browser again until this monotonic time.
_jwt_retry_after = 0.0
# A 403 can mean the library card behind the JWT expired (the token itself still looks valid),
# but also a genuinely forbidden issue. Re-login on 403 at most once per cooldown.
_last_forbidden_refresh = float("-inf")
# Id of the MLOL credential that produced the cached JWT; None if the token was loaded
# from the cache file (we then don't know which credential it belongs to).
_jwt_cred_id: int | None = None


class Chromium(object):
    _instance = []
    headless: bool = True

    def __init__(
        self,
        headless: bool = True,
        timeout: int = 0,
    ):
        self.headless = headless
        self.playwright = sync_playwright().start()
        self.browser = self.playwright.chromium.launch(headless=self.headless)
        self.context = self.browser.new_context(locale="en-GB")
        self.context.clear_cookies()

        self.timeout = timeout
        self.context.set_default_timeout(self.timeout)

    def __new__(
        cls,
        headless: bool = True,
        timeout: int = 0,
    ):
        if Chromium._instance:
            Chromium.__check_only_one_instance_alive()
            return weakref.proxy(Chromium._instance[0])
        else:
            instance_local = super().__new__(cls)
            Chromium._instance.append(instance_local)
            return instance_local

    def clean(self):
        logger.debug("Quitting Chromium...")
        if len(Chromium._instance) != 0:
            self.context.close()
            self.browser.close()
            self.playwright.stop()
            self._instance.remove(self)

    @staticmethod
    def get_chromium():
        if len(Chromium._instance) == 0:
            return Chromium(headless=HEADLESS, timeout=config.CHROMIUM_TIMEOUT)
        return Chromium._instance[0]

    def visit_site(self, page: Page, url: str) -> Response | None:
        response = page.goto(url)
        ok, status = self.__check_response_status(response)
        if not ok:
            self.clean()
        return response

    @staticmethod
    def __check_response_status(response: Response) -> tuple[bool, int]:
        if response.status != 200:
            logger.debug(f"Found status {response.status} for {response.url}")
            return False, response.status
        return True, response.status

    @staticmethod
    def __check_only_one_instance_alive():
        if len(Chromium._instance) != 1:
            logger.error("Weird behaviour, too many alive references...exiting...")
            notify_admin(
                "Browser session in an inconsistent state (too many Chromium instances). "
                "The JWT/login flow cannot continue and needs manual intervention.",
                dedupe_key="chromium-instances",
            )
            sys.exit("Weird behaviour, too many alive references...exiting...")


def _config_page(page: Page):
    window_size = {"width": 1920, "height": 1080}
    page.wait_for_load_state()
    page.set_viewport_size(viewport_size=window_size)
    page.set_default_timeout(config.CHROMIUM_TIMEOUT)

class MlolLoginError(Exception):
    """MLOL rejected this credential (wrong or expired card): it must not be retried as-is."""


def _perform_mlol_login(page: Page, username: str, password: str):
    logger.debug("Logging into MLOL...")
    page.click("#mainmenu button:has-text('Accedi')", timeout=config.CHROMIUM_TIMEOUT)
    page.fill("input[name='Username']", username, timeout=config.CHROMIUM_TIMEOUT)
    page.fill("input[name='Password']", password, timeout=config.CHROMIUM_TIMEOUT)
    page.click("#loginFormBlock button:has-text('Login')", timeout=config.CHROMIUM_TIMEOUT)

    # Failed login detection
    try:
        warning_failed_login = (page.text_content(".page-title") or "").lower()
        if "avviso" in warning_failed_login:
            raise MlolLoginError("MLOL rejected the login (wrong or expired card)")
    except TimeoutError:
        pass


def _get_auth_info(page: Page, chromium: Chromium) -> dict:
    _dismiss_mlol_modal(page)
    logger.debug("Clicking Esplora button...")
    page.click("#btnExplore", timeout=config.CHROMIUM_TIMEOUT)

    logger.debug("Clicking Edicola section...")
    newspapers_section = page.locator("#typology a[href='/search?idtype=600']")
    newspapers_section.click(timeout=config.CHROMIUM_TIMEOUT)

    logger.debug("Clicking Corriere della Sera...")
    corriere_sera = page.locator("a[href='/media/details/550276273']").first
    corriere_sera.click(timeout=config.CHROMIUM_TIMEOUT)

    logger.debug("Looking for Sfoglia online link...")
    pressreader_link = page.locator("a[href='/Media/View/550276273']")
    href = pressreader_link.get_attribute("href")
    if not href:
        logger.error("Sfoglia online link not found")
        return {}

    base_url = page.url.split("/media/")[0]
    href = f"{base_url}{href}"
    logger.debug("Navigating to PressReader: %s", href)

    try:
        with page.expect_response(lambda r: "authentication/v1/initialize" in r.url, timeout=30000) as resp_info:
            page.goto(href)
        return resp_info.value.json()
    except TimeoutError:
        logger.error("Timed out waiting for authentication/v1/initialize")
        return {}


def _dismiss_mlol_modal(page: Page):
    """Close any open modal (favourites, site-wide "Avviso" notices, ...) that would block clicks."""
    dismiss = page.locator(
        ".modal.show .modal-footer button[data-bs-dismiss='modal'], "
        ".modal.show .modal-footer button[data-dismiss='modal'], "
        ".modal.show .btn-close"
    )
    for _ in range(5):
        try:
            page.wait_for_selector(".modal.show", timeout=3000)
            dismiss.first.click(timeout=config.CHROMIUM_TIMEOUT)
            page.wait_for_selector(".modal.show", state="detached", timeout=config.CHROMIUM_TIMEOUT)
        except TimeoutError:
            return


def _login_and_capture(cred) -> tuple[str, datetime.datetime]:
    """Log into MLOL with one credential and return the PressReader JWT and its expiry.

    Raises MlolLoginError when MLOL rejects the credential.
    """
    chromium = Chromium.get_chromium()
    chromium.context.on("page", _config_page)
    chromium.context.new_page()

    try:
        logger.debug("Visiting MLOL (%s, user %s)...", cred.website, cred.username)
        page = chromium.context.pages[0]
        chromium.visit_site(page, cred.website)  # entrypoint
        _perform_mlol_login(page, cred.username, cred.password)
        _dismiss_mlol_modal(page)
        auth_info = _get_auth_info(page, chromium)

        jwt_token = auth_info.get("bearerToken", None)

        if not jwt_token:
            notify_admin(
                "JWT token could not be captured from PressReader. The login flow may have "
                "changed or MLOL is unavailable; downloads are blocked until this is resolved.",
                dedupe_key="jwt-capture-failed",
            )
            sys.exit("JWT token not found!")

        # Decode exp claim from JWT payload (middle segment, base64url)
        try:
            payload_b64 = jwt_token.split(".")[1]
            payload_b64 += "=" * (-len(payload_b64) % 4)  # pad
            payload = json.loads(__import__("base64").urlsafe_b64decode(payload_b64))
            expected_expiry = datetime.datetime.fromtimestamp(payload["exp"])
        except Exception:
            expected_expiry = datetime.datetime.now() + datetime.timedelta(hours=1)
        logger.info("JWT token captured successfully. Expires at %s. Token: %s", expected_expiry.isoformat(), jwt_token)
        return jwt_token, expected_expiry

    finally:
        chromium.clean()


def _get_jwt_logic() -> tuple[str, datetime.datetime, int]:
    """Return a JWT, trying the stored MLOL credentials in order.

    A credential MLOL rejects is marked invalid (and skipped from then on) before the next
    one is tried. Other failures (site down, page changed) don't invalidate anything.
    """
    creds = settings.active_mlol_credentials()
    if not creds:
        notify_admin(
            "No usable MLOL credentials: none is configured, or all of them were rejected by MLOL. "
            "Add or fix one in Settings; downloads are blocked until then.",
            dedupe_key="mlol-credentials-missing",
        )
        raise RuntimeError("No usable MLOL credentials (add one in Settings)")

    for cred in creds:
        try:
            token, expiry = _login_and_capture(cred)
        except MlolLoginError as e:
            logger.error("MLOL credential #%s (%s) rejected: %s", cred.id, cred.username, e)
            settings.mark_mlol_invalid(cred.id, str(e))
            notify_admin(
                f"MLOL credential '{cred.username}' ({cred.website}) was rejected and has been "
                "invalidated. The next credential, if any, is tried; fix or replace it in Settings.",
                dedupe_key=f"mlol-credential-invalid-{cred.id}",
            )
            continue
        settings.mark_mlol_success(cred.id)
        return token, expiry, cred.id

    notify_admin(
        "All MLOL credentials were rejected by MLOL. Add a valid one in Settings; "
        "downloads are blocked until then.",
        dedupe_key="mlol-credentials-missing",
    )
    raise RuntimeError("All MLOL credentials were rejected (add a valid one in Settings)")

def get_jwt() -> str:
    """
    Thread-safe JWT retrieval function.
    Caches the JWT to avoid multiple retrievals.
    """
    global _jwt_cache, _jwt_retry_after, _jwt_cred_id
    
    with _jwt_lock:
        if _jwt_cache is not None:
            logger.debug("Returning cached JWT")
            return _jwt_cache
        
        if _jwt_file.exists():
            with open(_jwt_file, "r") as f:
                _jwt_cache = f.read().strip()
                if _jwt_cache:
                    logger.debug("Loaded JWT from cache file")
                    return _jwt_cache
        
        # Back off after a failed login so a broken flow doesn't launch a browser
        # for every pending issue on every downloader cycle. Alerting is left to
        # the existing page-key failure counter, which still sees these errors.
        remaining = _jwt_retry_after - time.monotonic()
        if remaining > 0:
            raise RuntimeError(f"JWT login backing off after a failure; next attempt in {remaining:.0f}s")

        logger.info("Retrieving new JWT...")
        try:
            _jwt_cache, _, _jwt_cred_id = _get_jwt_logic()
        except BaseException:
            # BaseException: the known-bad paths in _get_jwt_logic call sys.exit().
            _jwt_retry_after = time.monotonic() + config.JWT_FAILURE_COOLDOWN
            logger.error(f"JWT login failed; backing off for {config.JWT_FAILURE_COOLDOWN}s")
            raise
        _jwt_retry_after = 0.0

        # save to file
        with open(_jwt_file, "w") as f:
            f.write(_jwt_cache)

        logger.info("JWT retrieved and cached successfully")
        return _jwt_cache

def reset_login_backoff():
    """Allow an immediate login attempt (e.g. after the credentials were edited in the UI)."""
    global _jwt_retry_after, _last_forbidden_refresh
    with _jwt_lock:
        _jwt_retry_after = 0.0
        _last_forbidden_refresh = float("-inf")


def invalidate_jwt():
    """Invalidate cached JWT"""
    global _jwt_cache, _jwt_cred_id
    with _jwt_lock:
        _jwt_cache = None
        _jwt_cred_id = None

        # remove cached file
        if _jwt_file.exists():
            _jwt_file.unlink()

        logger.info("JWT cache invalidated")


def _should_refresh_on_forbidden() -> bool:
    """True if a 403 may trigger a JWT refresh now (rate-limited, thread-safe)."""
    global _last_forbidden_refresh
    with _jwt_lock:
        now = time.monotonic()
        if now - _last_forbidden_refresh < config.JWT_FORBIDDEN_REFRESH_COOLDOWN:
            return False
        _last_forbidden_refresh = now
        return True


def is_cloudflare_block(response: requests.Response) -> bool:
    """True if a 403 is a Cloudflare challenge/block page rather than an answer from the API.

    Such a block says nothing about the MLOL card, so it must never invalidate a credential.
    """
    if response.status_code != 403:
        return False
    if "cloudflare" in (response.headers.get("server") or "").lower():
        return True
    return "Attention Required! | Cloudflare" in (response.text or "")[:2000]


def _invalidate_current_credential(reason: str) -> None:
    """Mark the credential behind the cached JWT invalid and drop the token."""
    cred_id = _jwt_cred_id
    if cred_id is not None:
        settings.mark_mlol_invalid(cred_id, reason)
        logger.error(f"MLOL credential #{cred_id} invalidated: {reason}")
        notify_admin(
            f"MLOL credential #{cred_id} was invalidated: {reason}. The next credential, if any, "
            "is being tried; fix or replace it in Settings.",
            dedupe_key=f"mlol-credential-invalid-{cred_id}",
        )
    invalidate_jwt()


def authorized_request(url: str, params: dict[str, str], entitlement_check=None) -> requests.Response:
    """Make an authorized GET request with JWT.

    On 401 the JWT is invalidated and the request retried once. On 403 (rate-limited) a JWT loaded
    from the cache file is replaced too, which picks up a card renewed behind a still-valid token.
    If a *freshly obtained* JWT gets 403, the card may have expired: entitlement_check(jwt) must then say
    whether that token can fetch a known-good issue (True / False / None if unknown). Only on False
    is the credential behind the token invalidated and the next one tried; True or None means the
    403 is specific to this request, so the credential is left alone.
    """
    jwt = get_jwt()
    headers = {
        "Authorization": f"Bearer {jwt}",
    }
    timeout = (config.REQUEST_TIMEOUT, config.REQUEST_TIMEOUT)
    response = requests.get(url, headers=headers, params=params, timeout=timeout)
    if response.status_code == 401:
        logger.info("Got 401, JWT expired: obtaining a new one...")
        invalidate_jwt()
        jwt = get_jwt()
        headers["Authorization"] = f"Bearer {jwt}"
        response = requests.get(url, headers=headers, params=params, timeout=timeout)
    elif response.status_code == 403 and is_cloudflare_block(response):
        # Not an auth problem: a new login or another card would be blocked the same way.
        logger.error("Request blocked by Cloudflare (403 'Attention Required'); not touching the credentials")
        notify_admin(
            "PressReader's requests are being blocked by Cloudflare (403 'Attention Required'). "
            "This is not a card problem: no credential was invalidated. Downloads stay blocked "
            "until the block lifts.",
            dedupe_key="pressreader-cloudflare-block",
        )
    elif response.status_code == 403 and _should_refresh_on_forbidden():
        if _jwt_cred_id is None:
            # Token loaded from the cache file: it may predate a renewed card, so log in again.
            logger.info("Got 403 with a cached JWT: obtaining a new one...")
            invalidate_jwt()
            jwt = get_jwt()
            headers["Authorization"] = f"Bearer {jwt}"
            response = requests.get(url, headers=headers, params=params, timeout=timeout)

        # Credentials blamed below are only suspects: they are confirmed bad only if a later
        # one gets through. If nothing works, the cause is not the cards (site-wide block,
        # PressReader outage...), so every suspect is restored.
        suspects: list[int] = []
        try:
            while (response.status_code == 403 and _jwt_cred_id is not None
                   and entitlement_check is not None and not is_cloudflare_block(response)):
                if entitlement_check(jwt) is not False:
                    break
                suspects.append(_jwt_cred_id)
                _invalidate_current_credential(
                    "PressReader refuses a freshly logged-in session even for a known-good issue "
                    "(card expired or without access)"
                )
                jwt = get_jwt()
                headers["Authorization"] = f"Bearer {jwt}"
                response = requests.get(url, headers=headers, params=params, timeout=timeout)
        finally:
            if suspects and not response.ok:
                logger.warning(
                    "No credential got through, so the cards are not to blame: restoring %s",
                    suspects,
                )
                for cred_id in suspects:
                    settings.update_mlol_credential(cred_id, invalid=False)
    return response


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.DEBUG,
        format="%(asctime)s.%(msecs)03d %(levelname)s %(module)s - %(funcName)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    token, expiration, _ = _get_jwt_logic()
    logging.info(f"JWT Token: {token}")
    logging.info(f"Expires at: {expiration}")
