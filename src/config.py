import os
from dotenv import load_dotenv

load_dotenv()

TOKEN          = os.environ['BOT_TOKEN']
ENCRYPTION_KEY = os.environ['ENCRYPTION_KEY']
DB_PATH        = os.environ.get('DB_PATH', 'data/zonein.db')
ADMIN_ID       = int(os.environ['ADMIN_ID']) if os.environ.get('ADMIN_ID') else None
