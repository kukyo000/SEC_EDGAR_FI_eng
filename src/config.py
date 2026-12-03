import os
import psycopg2
from dotenv import load_dotenv
from pathlib import Path
from dataclasses import dataclass, field
from pyrate_limiter import Duration, Limiter, Rate, InMemoryBucket
from datetime import datetime

#file imports

from .logging_setup import get_logger
from .db_conn import get_conn


env_path=Path(__file__).resolve().parent.parent/".env"
load_dotenv(dotenv_path=env_path)


logger= get_logger(__name__)


#validation check for empty or missing values

def required(check: str)-> str:
    value=os.getenv(check)
    if value is None or not value.strip():   
        raise ValueError(f"Required variable {check!r} is missing or empty.") 
    return value.strip()


#api rate limit config

class GroqRateLimit:
    def __init__(self):
        req_rate=[Rate(30, Duration.MINUTE),Rate(1000,Duration.DAY),]
        self.req_limiter=Limiter(InMemoryBucket(req_rate))
        
        tk_rate=[Rate(6000,Duration.MINUTE),Rate(200000,Duration.DAY),]
        self.tk_limiter=Limiter(InMemoryBucket(tk_rate))
        
    def acquire(self, estimated_tokens: int, item_key: str = os.getenv("GROQ_API_KEY"), blocking= True):
        """acquires permits for both 1 req and the est tk count.
        if bloking=true , pyrate limiter sleeps automatially until rate window opens
        """
        #check/aquire req count (weight=1)
        self.req_limiter.try_acquire(item_key,weight=1,blocking=blocking)
        
        #check/aquire est tk count (weight=estimated tokens)
        self.tk_limiter.try_acquire(item_key,weight=estimated_tokens,blocking=blocking)
        
# global credential variables config 
       
@dataclass(frozen=True)        
class configs:
    
    db_host: str= os.getenv("DB_HOST"," ")
    db_user: str= os.getenv("DB_USER"," ")
    db_pass: str= os.getenv("DB_PASSWORD"," ")
    db_name: str= os.getenv("DB_NAME"," ")
    api_key: str= os.getenv("GROQ_API_KEY"," ")
    sec_user_agent: str= required("SEC_USER_AGENT")
    
    @staticmethod
    def get_sec_rate_limit():
        sec_rate=[Rate(7,Duration.SECOND)]
        sec_limit=Limiter(InMemoryBucket(sec_rate))
        return sec_limit

    groq_rate_limit: GroqRateLimit= field(default_factory=GroqRateLimit)
    
    
    company_ticker_dict = {
   "AAPL": "0000320193",
    "MSFT": "0000789019",
    "GOOGL": "0001652044",
    "AMZN": "0001018724",
    "NVDA": "0001045810",
    "TSLA": "0001318605",
    "META": "0001326801",
    "ORCL": "0001341439",
    "INTC": "0000050863",
    "JPM": "0000019617",
    "BAC": "0000070858",
    "V": "0001403161",
    "JNJ": "0000200406",
    "PFE": "0000078003",
    "UNH": "0000731766",
    "XOM": "0002115436",
    "CVX": "0000093410",
    "WMT": "0000104169",
    "COST": "0000909832",
    "PG": "0000080424", 
}
    
    
    current_year = datetime.now().year
    start_date = f"{current_year - 8}-01-01"
    end_date = f"{current_year - 1}-12-31"
    
    
    FORM_TYPES=("10-K","10-Q",)
    XBRL_CHUNK_ROWS= 2_000_000
    
    # dynamic directory setup
    
    project_root: Path= Path(__file__).resolve().parent.parent

    RAW_DATA_DIR: Path = field(init=False)
    PROC_DATA_DIR: Path = field(init=False)
    VECTOR_DATA_DIR: Path = field(init=False)
    PROC_XBRL_DIR: Path = field(init=False)
    FS_RAW_DIR: Path = field(init=False)
    DB_FILE_PATH:Path = field(init=False)
    PROMPTS_DIR: Path = field(init=False)
    MARTS_DIR: Path = field(init=False)
    
    def __post_init__(self):
        # Set paths dynamically after initiation to bypass frozen=True restriction
        object.__setattr__(self, 'RAW_DATA_DIR', self.project_root/"data"/"raw")
        object.__setattr__(self, 'PROC_DATA_DIR', self.project_root/"data"/"processed")
        object.__setattr__(self, 'VECTOR_DATA_DIR', self.project_root/"data"/"vector_store")
        object.__setattr__(self, 'PROC_XBRL_DIR', self.project_root/self.PROC_DATA_DIR/"xbrl")
        object.__setattr__(self, 'FS_RAW_DIR', self.project_root/self.RAW_DATA_DIR/"financial_statements")
        object.__setattr__(self,'DB_FILE_PATH',self.project_root/"data"/"warehouse"/"sec_edgar.duckdb")
        object.__setattr__(self, "PROMPTS_DIR", self.project_root /"src"/"text_to_sql"/ "prompts")
        object.__setattr__(self, "MARTS_DIR", self.project_root / "dbt_project" / "models" / "marts")
        
        # Create directories only when the config object is actually instantiated
        for directory in (self.RAW_DATA_DIR, self.PROC_DATA_DIR, self.VECTOR_DATA_DIR,self.PROC_XBRL_DIR,self.FS_RAW_DIR, self.DB_FILE_PATH.parent,self.PROMPTS_DIR):
            try:
                directory.mkdir(parents=True, exist_ok=True)
            except Exception as e:
                print(f"Failed to create {directory}: {e}")
                raise
    
        
config=configs()
    
        
# validate neondb postgres database connection        
        
def check_conn():
    conn= None
    try:
        conn= get_conn()
        with conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()    
    except psycopg2.Error as e:
        logger.error(f"Error: {e}")
        raise
    finally:
        if conn:
            conn.close()
            logger.info("closed database connection")
        

if __name__ == "__main__":
    check_conn()


#child logging instance/object


logger.info(f"CONFIG setup finished.")    