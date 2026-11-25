import sys

from src.logging_setup import get_logger
from src.ingestion.sec_client import SECClient
from src.ingestion.exrt_xbrl import run_xbrl_extraction, check_outputs

# run with python -m scripts.run_ingestion 

logger=get_logger(__name__)

def main():
    with SECClient() as client:
        logger.info("STARTING XBRL EXTRACTION...")
        extraction_summary = run_xbrl_extraction(client)
        warn_list=check_outputs()
        
        try:
            if extraction_summary["failed"]:
                logger.fatal("%d quarters failed:-> %s \n ...now exiting with code 1...",len(extraction_summary["failed"]),extraction_summary["failed"])
                return 1
            if warn_list:
                logger.warning("WARNING:\n%s",",\n".join(map(str,warn_list)))
        except Exception as e:
            logger.exception(f"{e}: exception found")
        finally:
            logger.info("ENDING XBRL EXTRACTION...")
            return 0
            

if __name__=="__main__":
    sys.exit(main())
    