import zipfile
import csv
import requests
import pandas as pd 
from pathlib import Path
from functools import cache


from src.config import config
from src.logging_setup import get_logger
from .sec_client import SECClient 

logger=get_logger(__name__)

file_name_lst=("sub.txt","num.txt","tag.txt","pre.txt",)


SUB_COLS=("adsh", "cik", "name", "sic", "fye", "form", "period", "fy", "fp", "filed", "prevrpt","accepted", "afs", "countryba", "stprba", "cityba")
NUM_COLS=('adsh', 'tag', 'version', 'ddate', 'qtrs', 'uom', 'segments', 'coreg', 'value',)
TAG_COLS=('tag', 'version', 'custom', 'abstract', 'datatype', 'iord', 'crdr', 'tlabel',)
PRE_COLS = ("adsh", "report", "line", "stmt", "inpth", "tag", "version", "plabel", "negating")


REQUIRED_COLS= {"sub.txt": ("adsh", "cik", "form", "filed", "prevrpt"),
"num.txt": ("adsh", "tag", "version", "ddate", "qtrs", "uom", "value"),
"tag.txt": ("tag", "version"),
"pre.txt":("adsh", "tag", "version", "stmt")}


table_col_map = dict(zip(file_name_lst, (SUB_COLS, NUM_COLS, TAG_COLS, PRE_COLS)))


EXPECTED_FILES= set(file_name_lst)
CHUNKSIZE= config.XBRL_CHUNK_ROWS
NUM_ROW_LIMIT = 10_000_000
FILING_TOLERANCE = 1          # allowed deviation per company per form
OUTPUT_TABLES = ("sub", "num", "tag","pre")


def target_ciks(temp: dict) -> list[int]:
    return [int(v) for v in temp.values()]


def iso_to_int(date_val) -> int:
    return int(str(date_val)[:10].replace("-", ""))


def get_zip_paths(zip_dir: Path) -> list[Path]:
    return sorted(zip_dir.glob("*.zip"))
    
date_start= iso_to_int(config.start_date)
date_end= iso_to_int(config.end_date)
 
 
xbrl_zipfile_path: Path=config.PROC_XBRL_DIR
zip_file_paths= list(xbrl_zipfile_path.glob("*.zip"))


def find_member(zf: zipfile.ZipFile, filename: str):
   # returns the real member name in archive matching filename (case/path-insensitive)
    for name in zf.namelist():
        if Path(name).name.lower() ==  filename:
            return name
    return None


def validate_zip(zip_file: Path) -> bool:
    try:
        with zipfile.ZipFile(zip_file, "r") as zf:
            bad_member= zf.testzip()
            if bad_member is not None:
                logger.error("%s: CRC failure in member %s", zip_file.name, bad_member)
                return False

            present={Path(n).name.lower() for n in zf.namelist()}
            missing=sorted(EXPECTED_FILES - present)
            if missing:
                logger.error("%s: missing files %s", zip_file.name, missing)
                return False

            return True
    except (zipfile.BadZipFile, OSError) as e:
        logger.error("%s failed validation: %s", zip_file.name, e)
        return False


def normalize_chunk(chunk: pd.DataFrame, filename: str, cols: tuple) -> pd.DataFrame:
    missing_req=[c for c in REQUIRED_COLS[filename] if c not in chunk.columns]
    if missing_req:
        raise ValueError(f"{filename}: required columns missing: {missing_req}")
    for col in cols:
        if col not in chunk.columns: 
            chunk[col] =""
    return chunk[list(cols)]


def read_table(zf: zipfile.ZipFile, filename: str, cols: tuple, chunksize: int):
    # yields normalized chunks
    member=find_member(zf, filename)
    if member is None:
        raise FileNotFoundError(f"{filename} not found in archive")

    with zf.open(member) as fh:
        logger.info("opened: %s", member)
        reader= pd.read_csv(fh,sep="\t",dtype=str,keep_default_na=False,usecols=lambda col: col in cols,chunksize=chunksize,quoting=csv.QUOTE_NONE,on_bad_lines= "warn",encoding_errors= "replace",)
        for chunk in reader:
            yield normalize_chunk(chunk, filename, cols)

# grand_row_total= 0 
#comment out or delete for first initial run as module level loops will fail as initially there are no downloads present to work on

# for items in zip_file_paths:
#     is_valid= validate_zip(items)
#     if not is_valid:
#         logger.error(f"{items} is either corrupt or incomplete.")
#         continue 
#     with zipfile.ZipFile(items) as zfbox:   
#         for members,cols in table_col_map.items():
#             if members not in zfbox.namelist():
#                 logger.warning(f"{members} NOT FOUND IN NAMELIST")
#                 continue
#             data_read=read_table(zfbox,members,cols,CHUNKSIZE)
#             total_proccessed_rows=0
            
#             logger.info(f"passing {items}, {members}, {cols}, at chunksize of {CHUNKSIZE} into pandas reader func.")
            
#             logger.info(f"Processing: {members}...")
            
#             for chunk in data_read:
#                 current_chunk=len(chunk)
#                 missing_cols=[col for col in cols if col not in chunk.columns]
#                 for col_name in missing_cols:
#                     chunk[col_name]=""
#                 chunk=chunk[list(cols)]
#                 total_proccessed_rows+=current_chunk
                
#                 logger.info(f"Currently processing: {current_chunk}")
                
#                 logger.info(f"Total rows processed so far: {total_proccessed_rows}")
            
#             grand_row_total+=total_proccessed_rows
            
#             logger.info(f"Finished proccessing: {members}!, Total rows: {total_proccessed_rows}")
# logger.info(f"Finished processing zip box. Grand row count in current run: {grand_row_total}")


def filter_sub(zf,ciks: list[int],forms: list[str],start_int: int,end_int: int):
    kept=[]
    for chunk in read_table(zf,"sub.txt",SUB_COLS,CHUNKSIZE):
        cik_num=pd.to_numeric(chunk["cik"],errors="coerce")
        filed_num=pd.to_numeric(chunk["filed"], errors="coerce")
        
        # does not include filings later superseded
        # prevrpt stays as a column for dbt to flag amended filings. Amendments are excluded by form,
        # so dropping superseded originals would leave gaps.
        mask = (cik_num.isin(ciks) & filed_num.between(start_int, end_int) & chunk["form"].isin(forms))
        hit= chunk[mask]
        if not hit.empty:
            kept.append(hit)
    filtered_sub= pd.concat(kept, ignore_index= True) if kept else pd.DataFrame(columns= SUB_COLS)
    adsh_set= set(filtered_sub["adsh"])

    logger.info("sub.txt: %d submissions kept, %d unique adsh", len(filtered_sub), len(adsh_set))
    return filtered_sub, adsh_set
    
    
form= config.FORM_TYPES
ciks= target_ciks(config.company_ticker_dict) 
   


# all_filtered_subs: list[pd.DataFrame]= []
# master_adsh_set:set= set()
#comment out or delete for first initial run as module level loops will fail as initially there are no downloads present to work on

# for items in zip_file_paths:
#     is_valid= validate_zip(items)
#     if not is_valid:
#         logger.error(f"{items} is either corrupt or incomplete.")
#         continue 
#     with zipfile.ZipFile(items) as zf: 
#         current_filtered_sub,current_adsh_set=filter_sub(zf,ciks,form,date_start,date_end)
#         all_filtered_subs.append(current_filtered_sub)
#         master_adsh_set=master_adsh_set | current_adsh_set                

# master_filtered_subs=pd.concat(all_filtered_subs)

# logger.info(f"Finished all ZIPs. Total target submissions across all years/quarters: \n total target submissions: {len(master_filtered_subs)} \n total unique adsh golden tickets: {len(master_adsh_set)}")


def filter_num(zf, adsh_set: set):
    if not adsh_set:
        logger.info("no adsh for this zip, skipping num.txt")
        return pd.DataFrame(columns=NUM_COLS), 0

    scanned=0
    kept=[]
    for chunk in read_table(zf, "num.txt", NUM_COLS, CHUNKSIZE):
        scanned += len(chunk)
        # consolidated only
        mask=(chunk["adsh"].isin(adsh_set) & (chunk["segments"] == "") & (chunk["coreg"] == ""))
        hit= chunk[mask]
        if not hit.empty:
            kept.append(hit)

    if not kept:
        return pd.DataFrame(columns= NUM_COLS), scanned
    result= pd.concat(kept, ignore_index= True)
    logger.info("num.txt: %d rows kept of %d scanned", len(result), scanned)
    return result, scanned


# master_num: list[pd.DataFrame]= []
#comment out or delete for first initial run as module level loops will fail as initially there are no downloads present to work on    
    
# for items in zip_file_paths:
#     is_valid= validate_zip(items)
#     if not is_valid:
#         logger.error(f"{items} is either corrupt or incomplete.")
#         continue 
#     with zipfile.ZipFile(items) as zf: 
#         catch_num_chunk= filter_num(zf,master_adsh_set)
#         master_num.append(catch_num_chunk)
        
       
def filter_tag(zf,num_df)-> pd.DataFrame:
    tag_ver= num_df[["tag","version"]].drop_duplicates()
    
    if tag_ver.empty:
        logger.info("no tag for this zip. skipping tag.txt")
        return pd.DataFrame(columns= TAG_COLS)
    
    kept= []
    for chunk in read_table(zf,"tag.txt",TAG_COLS,CHUNKSIZE):
        filtered_chunk= pd.merge(chunk,tag_ver, on= ["tag" , "version"], how= "inner").drop_duplicates()
        if not filtered_chunk.empty:
            kept.append(filtered_chunk)
    if not kept:
        return pd.DataFrame(columns= TAG_COLS) 
    result=  pd.concat(kept,ignore_index= True).drop_duplicates()
    logger.info("tag.txt: %d ", len(result))
    return result 



# master_tag: list[pd.DataFrame]= []

#comment out or delete for first initial run as module level loops will fail as initially there are no downloads present to work on

# for items in zip_file_paths:
#     is_valid=validate_zip(items)
#     if not is_valid:
#         logger.error(f"{items} is either corrupt or incomplete.")
#         continue 
#     with zipfile.ZipFile(items) as zf:
#         catch_tag_chunk=filter_tag(zf,master_num)
#         master_tag.append(catch_tag_chunk)


def filter_pre(zf, adsh_set: set) -> pd.DataFrame:
    if not adsh_set:
        return pd.DataFrame(columns=PRE_COLS)
    kept=[]
    for chunk in read_table(zf, "pre.txt", PRE_COLS, CHUNKSIZE):
        hit= chunk[chunk["adsh"].isin(adsh_set)]
        if not hit.empty:
            kept.append(hit)
    logger.info("pre.txt: %d ", len(kept))
    return pd.concat(kept, ignore_index=True) if kept else pd.DataFrame(columns=PRE_COLS)
        
        
@cache
def output_paths(year: int, quarter:int )-> tuple[Path,Path,Path]:
    base= Path(config.PROC_XBRL_DIR)
    filename= f"{year}q{quarter}.parquet"
    return tuple(base / folder / filename for folder in OUTPUT_TABLES)

def quart_done (year:int, quarter: int)-> bool:
    return all(p.exists() for p in output_paths(year,quarter))

def save_quart(year:int, quarter:int, sub: pd.DataFrame, num: pd.DataFrame, tag: pd.DataFrame, pre: pd.DataFrame)-> None:
    finals=output_paths(year, quarter)
    tmps=[p.with_name(p.name + ".tmp") for p in finals]
    try:
        for df, final, tmp in zip((sub, num, tag,pre), finals, tmps):
            final.parent.mkdir(parents=True, exist_ok=True)
            df.astype("string").to_parquet(tmp, index= False, engine= "pyarrow")
        for tmp, final in zip(tmps, finals):
            tmp.replace(final)
    except Exception:
        for tmp in tmps:
            tmp.unlink(missing_ok= True)
        raise
    
    
def _download_valid_zip(client, year: int, quarter: int) -> Path:
    label= f"{year}q{quarter}"

    zip_path= Path(client.download_fs_dataset(year, quarter))
    if validate_zip(zip_path):
        return zip_path

    # download_bulk_file skips existing files, so the bad one must be deleted first
    logger.warning("%s: zip failed validation, deleting and re-downloading once", label)
    zip_path.unlink(missing_ok= True)

    zip_path= Path(client.download_fs_dataset(year, quarter))
    if not validate_zip(zip_path):
        zip_path.unlink(missing_ok= True)
        raise RuntimeError(f"{label}: zip still invalid after re-download")
    return zip_path


def process_quarter(client, year: int, quarter: int) -> str:
    label=f"{year}q{quarter}"

    # skip if all three outputs already exist
    if quart_done(year, quarter):
        logger.info("%s: already processed, skipped", label)
        return "skipped"

    #download + validate (one retry); 404 means not published yet
    try:
        zip_path =_download_valid_zip(client, year, quarter)
    except requests.HTTPError as e:
        status=e.response.status_code if e.response is not None else None
        if status == 404:
            logger.warning("%s: not published yet (404), skipping", label)
            return "unavailable"
        raise

    forms= [config.FORM_TYPES] if isinstance(config.FORM_TYPES, str) else list(config.FORM_TYPES)
    ciks= target_ciks(config.company_ticker_dict)
    start_int= iso_to_int(config.start_date)
    end_int=iso_to_int(config.end_date)

    # open the zip once, run the filters in order
    with zipfile.ZipFile(zip_path) as zf:
        sub_df, adsh_set= filter_sub(zf, ciks, forms, start_int, end_int)
        num_df, num_scanned= filter_num(zf, adsh_set)
        tag_df=filter_tag(zf, num_df)
        pre_df = filter_pre(zf, adsh_set)
   
    #commit point
    save_quart(year, quarter, sub_df, num_df, tag_df, pre_df)

    # summary
    logger.info("%s: done | sub kept=%d | num scanned=%d kept=%d | tag kept=%d | pre kept:%d",label, len(sub_df), num_scanned, len(num_df), len(tag_df), len(pre_df),)
    return "processed"


def run_xbrl_extraction(client):
    summary={"processed": [],
                 "skipped":[] ,
                 "unavailable":[] ,
                 "failed":[] ,}
    
    for year, quarter in client.quarters_between(config.start_date, config.end_date):
        label=f"{year}q{quarter}"       
        try:
            status=process_quarter(client, year, quarter)
            if status == "processed":
                summary["processed"].append(label)
            elif status == "skipped":
                summary["skipped"].append(label) 
            elif status == "unavailable":
                summary["unavailable"].append(label)
            else:
                logger.warning(f"unknown label, treating it as failure: {label}")
                summary["failed"].append(label)
        except Exception as e:
            logger.exception(f"{e}: exeption occured with {label}")
            summary["failed"].append(label)
    logger.info("%d: processed | %d: skipped | %d: unavailable | %d: failed",len(summary["processed"]),len(summary["skipped"]),len(summary["unavailable"]),len(summary["failed"]),)
    items=summary.get("failed")
    if items:
        for item in items:
            logger.warning(f"failed:{item}")
    
    return summary



def check_outputs():
    warnings=[]

    def warn(msg,*args):
        text=msg%args if args else msg
        logger.warning(text)
        warnings.append(text)

    output_dir=Path(config.PROC_XBRL_DIR)
    folders=OUTPUT_TABLES
    tables={}

    for folder_name in folders:
        folder_path=output_dir/folder_name
        df_list=[]                                    # reset per table
        if folder_path.is_dir():
            try:
                files=sorted(folder_path.glob("*.parquet"))
                if not files:
                    warn("No parquet files found in: %s", folder_path)
                for file_path in files:
                    df=pd.read_parquet(file_path, engine="pyarrow")
                    if not df.empty:                    # empty quarters are normal
                        df_list.append(df)
            except Exception as e:
                warn("Failed reading %s: %s",folder_path,e)
        else:
            warn("dir missing: %s",folder_path)

        if df_list:
            tables[folder_name]=pd.concat(df_list, ignore_index=True)
            logger.info("combined %d files for %s, total rows: %d",len(df_list), folder_name, len(tables[folder_name]))
        else:
            tables[folder_name]=pd.DataFrame(columns=table_col_map[f"{folder_name}.txt"])
            logger.info("no rows loaded for %s", folder_name)

    sub, num, tag=tables["sub"], tables["num"], tables["tag"]

        # A: filings per company per filing year, by form 
    try:
        if sub.empty:
            warn("Check A: sub is empty, no filings found")
        else:
            cik_to_ticker ={str(int(v)): k for k, v in config.company_ticker_dict.items()}
            sub= sub.assign(ticker=sub["cik"].str.strip().str.lstrip("0").map(cik_to_ticker),year=sub["filed"].str[:4],)
            n_years= int(config.end_date[:4])- int(config.start_date[:4])+1
            expected_per_form ={"10-K": n_years, "10-Q": 3 * n_years}

            for form_name,expected in expected_per_form.items():
                f = sub[sub["form"] == form_name]
                table =pd.crosstab(f["ticker"], f["year"]).reindex(list(config.company_ticker_dict), fill_value=0)
                logger.info("%s filings by ticker x filing year:\n%s",form_name,table.to_string())
                for t,n in table.sum(axis=1).items():
                    if abs(n-expected) > FILING_TOLERANCE:
                        warn("Check A: %s has %d %s filings, expected about %d",t,n,form_name, expected)
    except Exception as e:
        warn("Check A crashed: %s", e)

    #B: every adsh in num exists in sub
    try:
        orphans=set(num["adsh"]) - set(sub["adsh"])
        if orphans:
            warn("Check B: %d adsh in num not found in sub, e.g. %s", len(orphans), sorted(orphans)[:5])
    except Exception as e:
        warn("Check B crashed: %s", e)

    #  c: every (tag, version) in num exists in tag 
    try:
        used=num[["tag", "version"]].drop_duplicates()
        defined=tag[["tag", "version"]].drop_duplicates()
        merged=used.merge(defined, on=["tag", "version"], how="left", indicator=True)
        missing=merged[merged["_merge"] == "left_only"]
        if not missing.empty:
            warn("Check C: %d (tag, version) pairs in num missing from tag, e.g. %s",len(missing), missing[["tag", "version"]].head(5).values.tolist())
    except Exception as e:
        warn("Check C crashed: %s", e)

    # D: total num rows 
    try:
        logger.info("total num rows: %d (limit %d)", len(num), NUM_ROW_LIMIT)
        if len(num) > NUM_ROW_LIMIT:warn("Check D: num has %d rows, over the %d limit", len(num), NUM_ROW_LIMIT)
    except Exception as e:
        warn("Check D crashed: %s", e)
        
    if warnings:
        logger.warning("check_outputs finished with %d warning(s)", len(warnings))
    else:
        logger.info("check_outputs: all checks passed")
    return warnings
                                
                        
# if __name__ == "__main__":
#     with SECClient() as client:
#         print(run_xbrl_extraction(client))