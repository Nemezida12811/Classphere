import secrets
from datetime import datetime
from typing import Generator
from sqlalchemy import create_engine, inspect, text, Column, Integer, String, Boolean, DateTime, Text, Float, ForeignKey, JSON, Index
from sqlalchemy.orm import declarative_base, sessionmaker, Session
from app.config import settings

# SQLite needs connect_args for multithreading
connect_args = {"check_same_thread": False} if settings.DATABASE_URL.startswith("sqlite") else {}

engine = create_engine(
    settings.DATABASE_URL,
    connect_args=connect_args,
    echo=settings.DEBUG
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(50), unique=True, index=True, nullable=False)
    email = Column(String(120), unique=True, index=True, nullable=False)
    hashed_password = Column(String(255), nullable=False)
    full_name = Column(String(100), nullable=True)
    role = Column(String(20), default="student", nullable=False)  # student, teacher, admin
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)


# Access codes: no 0/O and 1/I/L so they are easy to read and type; 32^10 ~ 10^15 combinations.
ACCESS_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
ACCESS_CODE_LENGTH = 10


def new_access_code() -> str:
    return "".join(secrets.choice(ACCESS_CODE_ALPHABET) for _ in range(ACCESS_CODE_LENGTH))


class Location(Base):
    __tablename__ = "locations"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), unique=True, index=True, nullable=False)  # e.g., "Room 204", "Physics Lab"
    building = Column(String(50), nullable=False, default="Main")
    floor = Column(Integer, nullable=False, default=1)
    description = Column(Text, nullable=True)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    # Owner of the location (set by the /api/locations endpoints used by the frontend)
    admin_id = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    # Public id / access code shown to users (URLs, "join by id"). The integer `id` stays internal (FKs).
    # New locations get a random code; locations created before this column existed keep str(id).
    public_id = Column(String(16), unique=True, index=True, nullable=False, default=new_access_code)


class LocationMember(Base):
    """Users who joined a location (besides its admin)."""
    __tablename__ = "location_members"

    location_id = Column(Integer, ForeignKey("locations.id"), primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), primary_key=True)


class LocationDevice(Base):
    """A room: a device placed in a location. One device (id from telemetry, com-<hex>-fort) can be placed
    in several locations; each placement has its own display name and visibility."""
    __tablename__ = "location_devices"

    location_id = Column(Integer, ForeignKey("locations.id"), primary_key=True)
    device_id = Column(String(64), primary_key=True, index=True)
    name = Column(String(100), nullable=True)
    hidden = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class SensorReading(Base):
    """One telemetry measurement (already converted to physical units). `timestamp` is naive UTC."""
    __tablename__ = "sensor_readings"

    id = Column(Integer, primary_key=True, index=True)
    device_id = Column(String(64), index=True, nullable=False)
    temperature = Column(Float, nullable=False)
    humidity = Column(Float, nullable=False)
    gas = Column(Float, nullable=False)
    light = Column(Float, nullable=False)
    sound = Column(Float, nullable=False)
    units = Column(JSON, nullable=True)
    timestamp = Column(DateTime, nullable=False, index=True)

    # history queries filter by device and time range
    __table_args__ = (Index("ix_sensor_readings_device_ts", "device_id", "timestamp"),)


def get_db() -> Generator[Session, None, None]:
    """FastAPI Dependency for database session management."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    """Create database tables if they do not exist."""
    Base.metadata.create_all(bind=engine)
    # create_all does not add new indexes to tables that already exist (old school_env.db)
    for index in SensorReading.__table__.indexes:
        index.create(bind=engine, checkfirst=True)
    _migrate_legacy_devices()
    _add_location_public_id()


def _migrate_legacy_devices() -> None:
    """Old schema: table `devices` (one location per device). Copy its rows to `location_devices`, then drop it."""
    if "devices" not in inspect(engine).get_table_names():
        return
    with engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO location_devices (location_id, device_id, name, hidden, created_at) "
            "SELECT d.location_id, d.id, d.name, d.hidden, d.created_at FROM devices d "
            "WHERE d.location_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM location_devices ld "
            "WHERE ld.location_id = d.location_id AND ld.device_id = d.id)"
        ))
        conn.execute(text("DROP TABLE devices"))


def _add_location_public_id() -> None:
    """Old schema: `locations` without `public_id`. Add it and keep the old ids valid (public_id = str(id))."""
    columns = {c["name"] for c in inspect(engine).get_columns("locations")}
    if "public_id" not in columns:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE locations ADD COLUMN public_id VARCHAR(16)"))
    with engine.begin() as conn:
        conn.execute(text("UPDATE locations SET public_id = CAST(id AS VARCHAR(16)) WHERE public_id IS NULL"))
    for index in Location.__table__.indexes:
        index.create(bind=engine, checkfirst=True)
