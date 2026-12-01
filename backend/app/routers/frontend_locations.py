"""Locations / rooms (devices) in the format used by frontend/client (/api/locations/...).
The classic REST endpoints under /api/v1/locations stay untouched."""
from typing import Optional

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db import Location, LocationDevice, LocationMember, User, WeatherSnapshot, get_db, new_access_code
from app.errors import ConflictException, EntityNotFoundException, ForbiddenException, iso, ok
from app.repositories import SensorReadings
from app.security import get_current_user
from app.weather import (
    get_latest_cached_weather,
    get_weather_for_location,
    resolve_location_coordinates,
    truncate_address,
)

router = APIRouter(prefix="/api/locations", tags=["Locations (frontend API)"])


class LocationIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    address: Optional[str] = Field(None, max_length=200)
    latitude: Optional[float] = Field(None, ge=-90, le=90)
    longitude: Optional[float] = Field(None, ge=-180, le=180)
    timezone: Optional[str] = Field(None, max_length=64)


class LocationUpdateIn(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    address: Optional[str] = Field(None, max_length=200)
    latitude: Optional[float] = Field(None, ge=-90, le=90)
    longitude: Optional[float] = Field(None, ge=-180, le=180)
    timezone: Optional[str] = Field(None, max_length=64)


class TargetUserIn(BaseModel):
    targetUserId: str


class DeviceIn(BaseModel):
    deviceId: str = Field(..., min_length=1, max_length=64)
    name: Optional[str] = Field(None, max_length=100)


def _apply_geo_fields(loc: Location, db: Session, body: LocationIn | LocationUpdateIn, is_update: bool) -> bool:
    """Apply geographic fields to `loc`. Returns True if coordinates were changed/set."""
    fields_set = body.model_fields_set if is_update else {"address", "latitude", "longitude", "timezone"}
    geo_fields = {"address", "latitude", "longitude", "timezone"}
    if is_update and not (fields_set & geo_fields):
        return False

    old_coords = (loc.latitude, loc.longitude)
    address_raw = body.address.strip() if isinstance(body.address, str) else body.address
    has_coords = body.latitude is not None and body.longitude is not None

    # Explicit clear: address set to empty/null without coordinates
    if is_update and "address" in fields_set and not address_raw and not has_coords:
        loc.address = None
        loc.latitude = None
        loc.longitude = None
        loc.timezone = None
        db.query(WeatherSnapshot).filter(WeatherSnapshot.location_id == loc.id).delete(synchronize_session=False)
        return False

    if has_coords:
        loc.address = truncate_address(address_raw) or loc.address
        loc.latitude = float(body.latitude)
        loc.longitude = float(body.longitude)
        if "timezone" in fields_set:
            loc.timezone = (body.timezone or "").strip() or None
    elif address_raw:
        resolved = resolve_location_coordinates(address_raw)
        if resolved:
            loc.address = truncate_address(resolved["label"])
            loc.latitude = resolved["latitude"]
            loc.longitude = resolved["longitude"]
            loc.timezone = resolved.get("timezone")
        else:
            loc.address = truncate_address(address_raw)
            loc.latitude = None
            loc.longitude = None
            loc.timezone = None
    else:
        return False

    new_coords = (loc.latitude, loc.longitude)
    coords_changed = new_coords != old_coords
    if coords_changed and "timezone" not in fields_set:
        loc.timezone = None
    if coords_changed and loc.id is not None:
        db.query(WeatherSnapshot).filter(WeatherSnapshot.location_id == loc.id).delete(synchronize_session=False)
    return loc.latitude is not None and loc.longitude is not None and (coords_changed or not is_update)


def _serialize(db: Session, loc: Location, weather: Optional[dict] = None) -> dict:
    members = [m.user_id for m in db.query(LocationMember).filter(LocationMember.location_id == loc.id)]
    user_ids = list(dict.fromkeys(([loc.admin_id] if loc.admin_id else []) + members))
    devices = (db.query(LocationDevice).filter(LocationDevice.location_id == loc.id)
               .order_by(LocationDevice.created_at, LocationDevice.device_id).all())
    return {
        "id": loc.public_id,
        "name": loc.name,
        "adminId": str(loc.admin_id) if loc.admin_id else "",
        "userIds": [str(i) for i in user_ids],
        "deviceIds": [d.device_id for d in devices],
        "devices": [{"deviceId": d.device_id, "name": d.name or "", "hidden": bool(d.hidden)} for d in devices],
        "address": loc.address,
        "latitude": loc.latitude,
        "longitude": loc.longitude,
        "timezone": loc.timezone,
        "weather": weather,
        "createdAt": iso(loc.created_at),
    }


def _generate_public_id(db: Session) -> str:
    """Random access code that is not used yet (a clash is practically impossible, but cheap to rule out)."""
    while True:
        code = new_access_code()
        if not db.query(Location.id).filter(Location.public_id == code).first():
            return code


def find_location(db: Session, location_id: str) -> Location | None:
    """`location_id` is the public id (access code); codes are matched case-insensitively."""
    code = location_id.strip().upper()
    return db.query(Location).filter(Location.public_id == code).first() if code else None


def _get_location(db: Session, location_id: str) -> Location:
    loc = find_location(db, location_id)
    if not loc:
        raise EntityNotFoundException("Location not found")
    return loc


def _get_admin_location(db: Session, location_id: str, user: User) -> Location:
    loc = _get_location(db, location_id)
    if loc.admin_id != user.id:
        raise ForbiddenException("Only the location admin can do this")
    return loc


def _get_device(db: Session, loc: Location, device_id: str) -> LocationDevice:
    dev = db.query(LocationDevice).filter(
        LocationDevice.device_id == device_id, LocationDevice.location_id == loc.id).first()
    if not dev:
        raise EntityNotFoundException("Device not found in this location")
    return dev


@router.get("")
def list_locations(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    created = db.query(Location).filter(Location.admin_id == user.id).order_by(Location.id).all()
    joined_ids = [m.location_id for m in db.query(LocationMember).filter(LocationMember.user_id == user.id)]
    joined = (
        db.query(Location).filter(Location.id.in_(joined_ids), Location.admin_id != user.id).order_by(Location.id).all()
        if joined_ids else []
    )
    return ok({
        "created": [_serialize(db, l, get_latest_cached_weather(db, l.id)) for l in created],
        "joined": [_serialize(db, l, get_latest_cached_weather(db, l.id)) for l in joined],
    })


@router.post("", status_code=status.HTTP_201_CREATED)
def create_location(body: LocationIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    name = body.name.strip()
    if not name:
        raise ConflictException("Location name must not be empty")
    if db.query(Location).filter(Location.name == name).first():
        raise ConflictException(f"Location '{name}' already exists")
    loc = Location(name=name, building="Main", floor=1, is_active=True, admin_id=user.id,
                   public_id=_generate_public_id(db))
    should_fetch = _apply_geo_fields(loc, db, body, is_update=False)
    db.add(loc)
    db.commit()
    db.refresh(loc)
    weather = get_weather_for_location(db, loc, force_refresh=True) if should_fetch else None
    return ok({
        "id": loc.public_id,
        "name": loc.name,
        "adminId": str(user.id),
        "address": loc.address,
        "latitude": loc.latitude,
        "longitude": loc.longitude,
        "timezone": loc.timezone,
        "weather": weather,
    })


@router.get("/{location_id}")
def get_location(location_id: str, db: Session = Depends(get_db)):
    # Public on purpose: the frontend shows a location to visitors who are not logged in.
    loc = _get_location(db, location_id)
    weather = get_weather_for_location(db, loc)
    return ok(_serialize(db, loc, weather=weather))


@router.patch("/{location_id}")
def update_location(location_id: str, body: LocationUpdateIn, user: User = Depends(get_current_user),
                    db: Session = Depends(get_db)):
    loc = _get_admin_location(db, location_id, user)
    if "name" in body.model_fields_set and body.name is not None:
        name = body.name.strip()
        clash = db.query(Location).filter(Location.name == name, Location.id != loc.id).first()
        if clash or not name:
            raise ConflictException(f"Location '{name}' already exists" if clash else "Location name must not be empty")
        loc.name = name

    should_fetch = _apply_geo_fields(loc, db, body, is_update=True)
    db.commit()
    db.refresh(loc)
    weather = (
        get_weather_for_location(db, loc, force_refresh=True)
        if should_fetch
        else get_latest_cached_weather(db, loc.id)
    )
    return ok({
        "message": "Location updated",
        "name": loc.name,
        "address": loc.address,
        "latitude": loc.latitude,
        "longitude": loc.longitude,
        "timezone": loc.timezone,
        "weather": weather,
    })


@router.delete("/{location_id}")
def delete_location(location_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    loc = _get_admin_location(db, location_id, user)
    db.query(WeatherSnapshot).filter(WeatherSnapshot.location_id == loc.id).delete(synchronize_session=False)
    db.query(LocationMember).filter(LocationMember.location_id == loc.id).delete(synchronize_session=False)
    db.query(LocationDevice).filter(LocationDevice.location_id == loc.id).delete(synchronize_session=False)
    db.delete(loc)
    db.commit()
    return ok({"message": "Location deleted"})


# ---------------- users ----------------
@router.post("/{location_id}/users")
def add_user(location_id: str, body: TargetUserIn, user: User = Depends(get_current_user),
             db: Session = Depends(get_db)):
    """Join a location yourself (the frontend 'join by id' flow) or, as admin, add another user."""
    loc = _get_location(db, location_id)
    if not body.targetUserId.isdigit():
        raise EntityNotFoundException("User not found")
    target_id = int(body.targetUserId)
    if target_id != user.id and loc.admin_id != user.id:
        raise ForbiddenException("Only the location admin can add other users")
    if not db.query(User.id).filter(User.id == target_id).first():
        raise EntityNotFoundException("User not found")
    already = target_id == loc.admin_id or db.query(LocationMember).filter(
        LocationMember.location_id == loc.id, LocationMember.user_id == target_id).first()
    if not already:
        db.add(LocationMember(location_id=loc.id, user_id=target_id))
        db.commit()
    return ok({"message": "User already has access" if already else "User added to location"})


@router.delete("/{location_id}/users/{target_user_id}")
def remove_user(location_id: str, target_user_id: int, user: User = Depends(get_current_user),
                db: Session = Depends(get_db)):
    loc = _get_location(db, location_id)
    if target_user_id != user.id and loc.admin_id != user.id:
        raise ForbiddenException("Only the location admin can remove other users")
    if target_user_id == loc.admin_id:
        raise ConflictException("The location admin cannot be removed")
    member = db.query(LocationMember).filter(
        LocationMember.location_id == loc.id, LocationMember.user_id == target_user_id).first()
    if not member:
        raise EntityNotFoundException("User is not a member of this location")
    db.delete(member)
    db.commit()
    return ok({"message": "User removed from location"})


# ---------------- devices (rooms) ----------------
@router.post("/{location_id}/devices", status_code=status.HTTP_201_CREATED)
def add_device(location_id: str, body: DeviceIn, user: User = Depends(get_current_user),
               db: Session = Depends(get_db)):
    loc = _get_admin_location(db, location_id, user)
    device_id = body.deviceId.strip()
    if not SensorReadings.exists(db, device_id):
        raise EntityNotFoundException("Device not found: no telemetry received from it yet")
    # The same device may be placed in several locations, but only once per location.
    if db.query(LocationDevice).filter(
            LocationDevice.location_id == loc.id, LocationDevice.device_id == device_id).first():
        raise ConflictException("Device is already added to this location")
    name = (body.name or "").strip() or None
    db.add(LocationDevice(location_id=loc.id, device_id=device_id, name=name))
    db.commit()
    return ok({"message": "Device added to location"})


@router.patch("/{location_id}/devices/{device_id}/hide")
def hide_device(location_id: str, device_id: str, user: User = Depends(get_current_user),
                db: Session = Depends(get_db)):
    dev = _get_device(db, _get_admin_location(db, location_id, user), device_id)
    dev.hidden = True
    db.commit()
    return ok({"message": "Device hidden"})


@router.patch("/{location_id}/devices/{device_id}/show")
def show_device(location_id: str, device_id: str, user: User = Depends(get_current_user),
                db: Session = Depends(get_db)):
    dev = _get_device(db, _get_admin_location(db, location_id, user), device_id)
    dev.hidden = False
    db.commit()
    return ok({"message": "Device is visible again"})


@router.delete("/{location_id}/devices/{device_id}")
def remove_device(location_id: str, device_id: str, user: User = Depends(get_current_user),
                  db: Session = Depends(get_db)):
    """Removes the device from this location only; its other locations and its telemetry stay."""
    dev = _get_device(db, _get_admin_location(db, location_id, user), device_id)
    db.delete(dev)
    db.commit()
    return ok({"message": "Device removed from location"})
