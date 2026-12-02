import { useEffect, useState } from "react";
import { weatherApi } from "../newRestApiService.tsx";
import type { LocationGeoInput, PlaceSuggestion } from "./types.tsx";
import "./WeatherCard.css";

type PlacePickerProps = {
    value: LocationGeoInput;
    onChange: (next: LocationGeoInput) => void;
    placeholder?: string;
};

function formatCoords(lat: number, lon: number): string {
    const latDir = lat >= 0 ? "N" : "S";
    const lonDir = lon >= 0 ? "E" : "W";
    return `${Math.abs(lat).toFixed(4)}°${latDir}, ${Math.abs(lon).toFixed(4)}°${lonDir}`;
}

function PlacePicker({
    value,
    onChange,
    placeholder = "School, street & house no., or district (e.g. TUKE Košice)",
}: PlacePickerProps) {
    const [query, setQuery] = useState(value.address || "");
    const [suggestions, setSuggestions] = useState<PlaceSuggestion[]>([]);
    const [searching, setSearching] = useState(false);
    const [detecting, setDetecting] = useState(false);
    const [geoError, setGeoError] = useState<string | null>(null);
    const [showResults, setShowResults] = useState(false);
    const [showManualCoords, setShowManualCoords] = useState(false);
    const [manualCoordsText, setManualCoordsText] = useState("");

    useEffect(() => {
        setQuery(value.address || "");
    }, [value.address]);

    useEffect(() => {
        const trimmed = query.trim();
        // Don't search if the user just picked a suggestion or auto-detected coordinates matching the query
        if (trimmed.length < 2 || (value.latitude != null && value.address === trimmed)) {
            setSuggestions([]);
            setSearching(false);
            return;
        }

        let cancelled = false;
        const timer = window.setTimeout(async () => {
            try {
                setSearching(true);
                const token = localStorage.getItem('token') || undefined;
                const res = await weatherApi.searchPlaces(trimmed, 6, token);
                if (!cancelled) {
                    setSuggestions(res.results || []);
                    setShowResults(true);
                }
            } catch (err) {
                console.error("Failed to search places:", err);
                if (!cancelled) {
                    setSuggestions([]);
                }
            } finally {
                if (!cancelled) {
                    setSearching(false);
                }
            }
        }, 350);

        return () => {
            cancelled = true;
            window.clearTimeout(timer);
        };
    }, [query, value.address, value.latitude]);

    const handleInputChange = (nextText: string) => {
        setQuery(nextText);
        setGeoError(null);
        setShowResults(true);
        // Clear resolved coordinates while editing text; backend will auto-resolve if submitted directly
        onChange({
            address: nextText,
            latitude: null,
            longitude: null,
            timezone: null,
        });
    };

    const handleSelect = (place: PlaceSuggestion) => {
        setQuery(place.label);
        setSuggestions([]);
        setShowResults(false);
        setGeoError(null);
        onChange({
            address: place.label,
            latitude: place.latitude,
            longitude: place.longitude,
            timezone: place.timezone ?? null,
        });
    };

    const handleDetectCurrent = () => {
        if (!navigator.geolocation) {
            setGeoError("Browser geolocation is not supported on this device.");
            return;
        }
        setDetecting(true);
        setGeoError(null);
        navigator.geolocation.getCurrentPosition(
            async (pos) => {
                const lat = Number(pos.coords.latitude.toFixed(6));
                const lon = Number(pos.coords.longitude.toFixed(6));
                try {
                    const token = localStorage.getItem('token') || undefined;
                    const place = await weatherApi.reverseGeocode(lat, lon, token);
                    setQuery(place.label);
                    setSuggestions([]);
                    setShowResults(false);
                    onChange({
                        address: place.label,
                        latitude: place.latitude ?? lat,
                        longitude: place.longitude ?? lon,
                        timezone: place.timezone ?? null,
                    });
                } catch {
                    const fallback = `${lat.toFixed(4)}, ${lon.toFixed(4)}`;
                    setQuery(fallback);
                    onChange({ address: fallback, latitude: lat, longitude: lon, timezone: null });
                } finally {
                    setDetecting(false);
                }
            },
            (err) => {
                setDetecting(false);
                setGeoError(
                    err.code === err.PERMISSION_DENIED
                        ? "Location permission denied. Enter school name or address manually."
                        : "Could not detect your location. Enter school name or address manually."
                );
            },
            { enableHighAccuracy: true, timeout: 10000 }
        );
    };

    const handleApplyManualCoords = async () => {
        const parts = manualCoordsText.split(/[,\s;]+/).map((p) => p.trim()).filter(Boolean);
        if (parts.length !== 2) {
            setGeoError("Enter latitude and longitude separated by comma, e.g. 48.7331, 21.2440");
            return;
        }
        const lat = Number(parts[0]);
        const lon = Number(parts[1]);
        if (Number.isNaN(lat) || Number.isNaN(lon) || lat < -90 || lat > 90 || lon < -180 || lon > 180) {
            setGeoError("Invalid coordinates. Latitude must be -90..90 and longitude -180..180.");
            return;
        }
        setDetecting(true);
        setGeoError(null);
        try {
            const token = localStorage.getItem('token') || undefined;
            const place = await weatherApi.reverseGeocode(lat, lon, token);
            setQuery(place.label);
            setSuggestions([]);
            setShowResults(false);
            setShowManualCoords(false);
            onChange({
                address: place.label,
                latitude: lat,
                longitude: lon,
                timezone: place.timezone ?? null,
            });
        } catch {
            const fallback = `${lat.toFixed(4)}, ${lon.toFixed(4)}`;
            setQuery(fallback);
            setShowManualCoords(false);
            onChange({ address: fallback, latitude: lat, longitude: lon, timezone: null });
        } finally {
            setDetecting(false);
        }
    };

    const handleClear = () => {
        setQuery("");
        setSuggestions([]);
        setShowResults(false);
        setGeoError(null);
        onChange({
            address: "",
            latitude: null,
            longitude: null,
            timezone: null,
        });
    };

    return (
        <div className="place-picker">
            <div className="place-picker-top">
                <label className="place-picker-label">Exact school / address (weather)</label>
                <div className="place-picker-tools">
                    <button
                        type="button"
                        className="place-picker-tool-btn"
                        onClick={handleDetectCurrent}
                        disabled={detecting}
                        title="Detect school building from browser GPS"
                    >
                        {detecting ? "Locating…" : "📍 Auto-detect"}
                    </button>
                    <button
                        type="button"
                        className="place-picker-tool-btn"
                        onClick={() => {
                            setShowManualCoords((prev) => !prev);
                            if (!manualCoordsText && value.latitude != null && value.longitude != null) {
                                setManualCoordsText(`${value.latitude}, ${value.longitude}`);
                            }
                        }}
                        title="Paste exact coordinates from Google Maps / OSM"
                    >
                        Coords
                    </button>
                </div>
            </div>

            <div className="place-picker-input-row">
                <input
                    type="text"
                    placeholder={placeholder}
                    className="input"
                    value={query}
                    onChange={(e) => handleInputChange(e.target.value)}
                    onFocus={() => suggestions.length > 0 && setShowResults(true)}
                />
                {query.trim().length > 0 && (
                    <button
                        type="button"
                        className="place-picker-clear"
                        onClick={handleClear}
                        title="Clear weather location"
                    >
                        ×
                    </button>
                )}
            </div>

            {showManualCoords && (
                <div className="place-picker-coords-box">
                    <input
                        type="text"
                        placeholder="lat, lon (e.g. 48.7331, 21.2440)"
                        className="input place-picker-coords-input"
                        value={manualCoordsText}
                        onChange={(e) => setManualCoordsText(e.target.value)}
                    />
                    <button
                        type="button"
                        className="place-picker-apply-btn"
                        onClick={handleApplyManualCoords}
                        disabled={detecting}
                    >
                        Apply
                    </button>
                </div>
            )}

            {geoError && <div className="place-picker-error">{geoError}</div>}

            {value.latitude != null && value.longitude != null && (
                <div className="place-picker-selected">
                    Exact weather point: {formatCoords(value.latitude, value.longitude)}
                </div>
            )}

            {searching && <div className="place-picker-hint">Searching exact places…</div>}

            {!searching && showResults && suggestions.length > 0 && (
                <ul className="place-picker-list">
                    {suggestions.map((place, index) => (
                        <li key={`${place.latitude}-${place.longitude}-${index}`}>
                            <button
                                type="button"
                                className="place-picker-option"
                                onClick={() => handleSelect(place)}
                            >
                                <div className="place-picker-option-head">
                                    <span className="place-picker-option-name">{place.name}</span>
                                    {place.category && (
                                        <span className="place-picker-option-tag">{place.category}</span>
                                    )}
                                </div>
                                <span className="place-picker-option-label">{place.label}</span>
                                <span className="place-picker-option-coords">
                                    {formatCoords(place.latitude, place.longitude)}
                                </span>
                            </button>
                        </li>
                    ))}
                </ul>
            )}

            {!searching && showResults && query.trim().length >= 2 && value.latitude == null && suggestions.length === 0 && (
                <div className="place-picker-hint">
                    No match yet. Try adding the city (e.g. &quot;Letná 9, Košice&quot; or &quot;TUKE Košice&quot;) or use Auto-detect / Coords.
                </div>
            )}
        </div>
    );
}

export default PlacePicker;
