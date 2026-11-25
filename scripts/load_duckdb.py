import sys
import duckdb

from pathlib import Path

from src.config import config 
from src.logging_setup import get_logger

# python -m scripts.load_duckdb

logger=get_logger(__name__)

SCHEMA="raw"
TABLES ={"sub": "sub_raw","num": "num_raw","tag": "tag_raw", "pre": "pre_raw"}

def parquet_glob(folder: str)-> str:
    path=(Path(config.PROC_XBRL_DIR)/folder/"*.parquet").as_posix()
    return path.replace("'","''")
    

def main()->int:
    logger.info("STARTING DUCKDB LOAD INTO: %s",config.DB_FILE_PATH)
    xbrl_dir=Path(config.PROC_XBRL_DIR)
    
    for folder in TABLES:
        if not list((xbrl_dir / folder).glob("*.parquet")):
            logger.error("No parquet files in %s. Run ingestion first.", xbrl_dir / folder)
            return 1
        
    conn= duckdb.connect(str(config.DB_FILE_PATH))
    try:
        conn.execute(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}")
        
        conn.execute("BEGIN TRANSACTION")
        try:
            for folder, table in TABLES.items():
                parquet_pattern=parquet_glob(folder)
                conn.execute(f"CREATE OR REPLACE TABLE {SCHEMA}.{table} AS " f"select *from read_parquet('{parquet_pattern}',union_by_name=true)")
                logger.info("loaded %s.%s",SCHEMA,table)
            conn.execute("COMMIT")
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            raise
        
        ok=True
        for folder, table in TABLES.items():
            pattern=parquet_glob(folder)
            in_table=conn.execute(f"select count(*) from {SCHEMA}.{table}").fetchone()[0]
            in_file=conn.execute(f"select count(*) from read_parquet('{pattern}')").fetchone()[0]
            logger.info("%s: table rows=%d | file rows=%d",table,in_table,in_file)
            if in_table != in_file:
                logger.error("%s: row count mismathc",table)
                ok=False
                
        non_text= conn.execute("select  table_name, column_name, data_type FROM information_schema.columns " f"WHERE table_schema = '{SCHEMA}' AND data_type != 'VARCHAR'").fetchall()
        if non_text:
            logger.warning("non-string ccolumn found: %s",non_text)
        return 0 if ok else 1
    
    except Exception as e:
        logger.exception(f"duckdb loading failed: {e}")
        return 1
    finally:
        conn.close()
        
if __name__=="__main__":
    sys.exit(main())