import os
import psycopg2
from dotenv import load_dotenv
from pathlib import Path

from .logging_setup import get_logger

logger=get_logger(__name__)

env_path=Path(__name__).resolve().parent.parent/".env"
load_dotenv(dotenv_path=env_path)

def get_conn():
    """connect to neondb postgres db and return the conn"""
    try:
        conn=psycopg2.connect(
            host=os.getenv('DB_HOST'),
            user=os.getenv('DB_USER'),
            password=os.getenv('DB_PASSWORD'),
            dbname=os.getenv('DB_NAME'),
            port=os.getenv('DB_PORT'),
            sslmode="require",
            connect_timeout=5,
        )
        logger=get_logger(__name__)
        logger.info("database connection successful")
        return conn
    except psycopg2.Error as e:
        logger.error(f"failed to connect to database: {e}")
        raise

if __name__=="__main__":
    get_conn() 


# sample use template 

# from db_connection import get_connection

# def fetch_data():
#     conn = get_connection()
#     if conn:
#         with conn.cursor() as cursor:
#             cursor.execute("SELECT * FROM your_table_name;")
#             rows = cursor.fetchall()
#             for row in rows:
#                 print(row)
#         conn.close()  # Always close the connection
