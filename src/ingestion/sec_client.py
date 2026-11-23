import re
import requests
import time
import json
from datetime import date
from pathlib import Path
from pyrate_limiter import Duration, Limiter, Rate, InMemoryBucket


#file imports
from src.config import config
from src.logging_setup import get_logger


logger=get_logger(__name__)


def validate_sec_user_agent(value: str) -> str:
    #  ensures string exists and is non-empty
    if not value or not value.strip():
        msg = "Required variable 'sec_user_agent' is missing or empty."
        logger.error(msg)
        raise ValueError(msg)
    
    logger.info("sec_user_agent empty check passed")

    # Validates the format: "Name email@domain.com" or "Name <email@domain.com>"
    pattern = r"^[A-Za-z\s]+\s+<?[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}>?$"
    
    if not re.match(pattern, value.strip()):
        msg = f"sec_user_agent pattern check failed. Got: '{value}'. Expected format: 'Name AdminContact@domain.com'"
        logger.error(msg)
        raise ValueError(msg)

    logger.info("sec_user_agent passed pattern check")
    return value.strip()
        

sec_user_agent: str = config.sec_user_agent
validate_sec_user_agent(sec_user_agent)
raw_dir: Path= config.FS_RAW_DIR


sec_rate_limit=config.get_sec_rate_limit()


SEC_MAIN_BASE_URL= "https://www.sec.gov"
SEC_API_DATA_URL= "https://data.sec.gov"

METADATA_DIR = config.RAW_DATA_DIR / "metadata"
FILINGS_DIR = config.RAW_DATA_DIR / "filings_10k"
METADATA_TTL = 24 * 3600  # refresh cached metadata after 24h

TICKER_MAP_URL = f"{SEC_MAIN_BASE_URL}/files/company_tickers.json"
FS_DATASET_URL = SEC_MAIN_BASE_URL + "/files/dera/data/financial-statement-data-sets/{year}q{quarter}.zip"
TIMEOUT_JSON=(5,10)
TIMEOUT_BULK=(5,60)
       
MAX_RETRIES=4  #upto 5 allowed
RETRY_STATUS = {429, 500, 502, 503, 504}
BACKOFF = 1.0


class SECClient:
    def __init__(self):
        self.session=requests.session()
        self.session.headers.update({"User-Agent": f"{sec_user_agent}","Accept-Encoding": "gzip, deflate"})

    
    def __enter__(self):
        return self
    
    
    def __exit__(self, exc_type, exc_val, exc_tb):
        self.session.close()
        return False
    

    def _request(self, method, url, timeout, **kwargs):
        for attempt in range(MAX_RETRIES + 1):
            sec_rate_limit.try_acquire("sec_request", blocking=True)
            response = None
            try:
                response = self.session.request(method, url, timeout=timeout, **kwargs)
            except (requests.ConnectionError, requests.Timeout) as e:
                logger.warning(f"Attempt {attempt + 1} failed for {url}: {e}")

            wait = BACKOFF * 2 ** attempt
            if response is not None:
                if response.status_code not in RETRY_STATUS | {403}:
                    response.raise_for_status()  # 404 etc. raise immediately
                    return response
                wait = 60 if response.status_code == 403 else wait  # 403 = SEC block, cool down
                wait = int(response.headers.get("Retry-After", wait))
                response.close()
                logger.warning(f"HTTP {response.status_code} for {url}, retrying in {wait}s")
            time.sleep(wait)
        raise requests.RetryError(f"Gave up on {url} after {MAX_RETRIES + 1} attempts")
    
        
    def get_json(self,url: str)-> dict:
        response=self._request("GET", url, timeout=TIMEOUT_JSON)
        try:
            return response.json()
        except ValueError:
            logger.error(f"Invalid JSON from {url}")
            raise
    
        
    def download_bulk_file(self, url: str, dest_dir: Path, filename: str) -> Path:
        dest_dir.mkdir(parents=True, exist_ok=True)
        final = dest_dir / filename
        if final.exists():
            logger.info(f"{filename} already exists, skipping")
            return final
        part = final.with_name(final.name + ".part")
        try:
            with self._request("GET", url, timeout=TIMEOUT_BULK, stream=True) as r:
                expected = int(r.headers.get("Content-Length", 0))
                with open(part, "wb") as f:
                    for chunk in r.iter_content(chunk_size=1024 * 1024):
                        f.write(chunk)
            # size check is only valid when the body isn't gzip-decoded
            if expected and not r.headers.get("Content-Encoding") and part.stat().st_size != expected:
                raise IOError(f"Incomplete download: {filename}")
            part.replace(final)
        except Exception:
            part.unlink(missing_ok=True)
            raise
        return final   
        
        # ---------- helpers ----------
    @staticmethod
    def pad_cik(cik) -> str:
        return str(cik).zfill(10)

    @staticmethod
    def quarters_between(start_date: str, end_date: str):
        """Yields (year, quarter) covering the filing-date window."""
        s, e = date.fromisoformat(start_date), date.fromisoformat(end_date)
        y, q = s.year, (s.month - 1) // 3 + 1
        last = (e.year, (e.month - 1) // 3 + 1)
        while (y, q) <= last:
            yield y, q
            y, q = (y + 1, 1) if q == 4 else (y, q + 1)

    def _cached_json(self, url: str, cache_file: Path, ttl: int = METADATA_TTL):
        if cache_file.exists() and time.time() - cache_file.stat().st_mtime < ttl:
            logger.info(f"Using cached {cache_file.name}")
            return json.loads(cache_file.read_text(encoding="utf-8"))
        data = self.get_json(url)
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.replace(cache_file)
        return data

    # ---------- URL builders ----------
    @staticmethod
    def filing_doc_url(cik, accession: str, primary_doc: str) -> str:
        return f"{SEC_MAIN_BASE_URL}/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/{primary_doc}"

    @staticmethod
    def fs_dataset_url(year: int, quarter: int) -> str:
        return FS_DATASET_URL.format(year=year, quarter=quarter)

    # ---------- lookups ----------
    def get_ticker_cik_map(self) -> dict[str, str]:
        data = self._cached_json(TICKER_MAP_URL, METADATA_DIR / "company_tickers.json")
        return {v["ticker"].upper(): self.pad_cik(v["cik_str"]) for v in data.values()}

    def get_submissions(self, cik) -> list[dict]:
        """Full filing history: 'recent' block + all older paginated pages, as a list of dicts."""
        cik = self.pad_cik(cik)
        base = f"{SEC_API_DATA_URL}/submissions/"
        main = self._cached_json(f"{base}CIK{cik}.json", METADATA_DIR / f"submissions_{cik}.json")
        pages = [main["filings"]["recent"]]
        for f in main["filings"].get("files", []):
            pages.append(self._cached_json(base + f["name"], METADATA_DIR / f["name"]))
        filings = []
        for page in pages:
            keys = list(page.keys())
            filings += [dict(zip(keys, row)) for row in zip(*page.values())]
        return filings

    def get_10k_filings(self, cik, start_date: str, end_date: str) -> list[dict]:
        """10-K only (no 10-K/A), filtered by filing date (ISO strings compare correctly)."""
        out = []
        for f in self.get_submissions(cik):
            if f["form"] != "10-K" or not (start_date <= f["filingDate"] <= end_date):
                continue
            out.append({
                "cik": self.pad_cik(cik),
                "accession": f["accessionNumber"],
                "filing_date": f["filingDate"],
                "report_date": f["reportDate"],
                "primary_document": f["primaryDocument"],
            })
        return sorted(out, key=lambda x: x["filing_date"])

    # ---------- download wrappers ----------
    def download_fs_dataset(self, year: int, quarter: int) -> Path:
        return self.download_bulk_file(self.fs_dataset_url(year, quarter), raw_dir, f"{year}q{quarter}.zip")

    def download_10k(self, ticker: str, filing: dict) -> Path:
        ticker = ticker.upper()
        url = self.filing_doc_url(filing["cik"], filing["accession"], filing["primary_document"])
        suffix = Path(filing["primary_document"]).suffix or ".htm"
        return self.download_bulk_file(url, FILINGS_DIR / ticker, f"{ticker}_{filing['report_date']}_10K{suffix}")     