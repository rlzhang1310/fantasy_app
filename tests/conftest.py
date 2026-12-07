import os

# Tests never read the developer's .env (keys, database paths), so a filled-in file cannot change results.
os.environ["FANTASY_NO_DOTENV"] = "1"
