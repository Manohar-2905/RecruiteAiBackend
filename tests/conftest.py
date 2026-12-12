import os

# These values never connect to a database; integration tests use separate explicit credentials.
os.environ["DATABASE_URL"] = "postgresql+psycopg://unit:unit@localhost:5432/recruitai_unit"
os.environ["SECRET_KEY"] = "unit-test-only-secret-key-not-for-real-deployment"
os.environ["COOKIE_SECURE"] = "false"
