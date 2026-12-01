import type { LocationWeather } from "./types.tsx";
import "./WeatherCard.css";

type WeatherCardProps = {
    address?: string | null;
    latitude?: number | null;
    longitude?: number | null;
    weather?: LocationWeather | null;
    compact?: boolean;
    isOwner?: boolean;
    refreshing?: boolean;
    onRefresh?: () => void;
    onConfigure?: () => void;
};

function getWeatherIcon(weather: LocationWeather): string {
    if (weather.isStorm) return "⛈️";
    if (weather.isSnowing) return "❄️";
    if (weather.isRaining) return "🌧️";
    if (weather.weatherCode === 45 || weather.weatherCode === 48) return "🌫️";
    if (weather.cloudCover >= 75) return "☁️";
    if (weather.cloudCover >= 25) return weather.isDay ? "⛅" : "☁️";
    return weather.isDay ? "☀️" : "🌙";
}

function formatUpdatedTime(isoString?: string): string {
    if (!isoString) return "";
    const date = new Date(isoString);
    if (Number.isNaN(date.getTime())) return "";
    return date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function formatCoords(lat?: number | null, lon?: number | null): string {
    if (lat == null || lon == null) return "";
    const latDir = lat >= 0 ? "N" : "S";
    const lonDir = lon >= 0 ? "E" : "W";
    return `${Math.abs(lat).toFixed(4)}°${latDir}, ${Math.abs(lon).toFixed(4)}°${lonDir}`;
}

function WeatherCard({
    address,
    latitude,
    longitude,
    weather,
    compact = false,
    isOwner = false,
    refreshing = false,
    onRefresh,
    onConfigure,
}: WeatherCardProps) {
    if (!address && !weather) {
        return (
            <div className={`weather-card weather-card--empty ${compact ? "weather-card--compact" : ""}`}>
                <div className="weather-card-empty-text">
                    <span className="weather-card-title">Outdoor weather not set</span>
                    <span className="weather-card-subtitle">
                        Add your exact school or street address to collect hyper-local outdoor weather automatically.
                    </span>
                </div>
                {isOwner && onConfigure && (
                    <button type="button" className="weather-action-btn" onClick={onConfigure}>
                        Set address
                    </button>
                )}
            </div>
        );
    }

    if (!weather) {
        return (
            <div className={`weather-card weather-card--empty ${compact ? "weather-card--compact" : ""}`}>
                <div className="weather-card-empty-text">
                    <span className="weather-card-title">Outdoor weather · {address}</span>
                    <span className="weather-card-subtitle">
                        Weather data is currently unavailable. Check school address settings or try refreshing.
                    </span>
                </div>
                <div className="weather-card-actions">
                    {onRefresh && (
                        <button type="button" className="weather-action-btn" onClick={onRefresh} disabled={refreshing}>
                            {refreshing ? "Refreshing…" : "Retry"}
                        </button>
                    )}
                    {isOwner && onConfigure && (
                        <button type="button" className="weather-action-btn" onClick={onConfigure}>
                            Edit location
                        </button>
                    )}
                </div>
            </div>
        );
    }

    const updated = formatUpdatedTime(weather.fetchedAt);
    const coordsLabel = formatCoords(latitude, longitude);

    return (
        <div className={`weather-card ${compact ? "weather-card--compact" : ""}`}>
            <div className="weather-card-main">
                <div className="weather-card-primary">
                    <span className="weather-icon" aria-hidden="true">{getWeatherIcon(weather)}</span>
                    <div>
                        <div className="weather-temp-row">
                            <span className="weather-temp">{weather.temperature.toFixed(1)} °C</span>
                            <span className="weather-condition">{weather.condition}</span>
                        </div>
                        <div className="weather-location-line">
                            <span>Outdoor · {address || "Configured location"}</span>
                            {coordsLabel && <span className="weather-updated">{coordsLabel}</span>}
                            {updated && <span className="weather-updated">Updated {updated}{weather.stale ? " (cached)" : ""}</span>}
                        </div>
                    </div>
                </div>

                <div className="weather-metrics">
                    {weather.apparentTemperature != null && (
                        <div className="weather-metric">
                            <span className="weather-metric-label">Feels like</span>
                            <span className="weather-metric-value">{weather.apparentTemperature.toFixed(1)} °C</span>
                        </div>
                    )}
                    <div className="weather-metric">
                        <span className="weather-metric-label">Humidity</span>
                        <span className="weather-metric-value">{Math.round(weather.humidity)}%</span>
                    </div>
                    <div className="weather-metric">
                        <span className="weather-metric-label">Wind</span>
                        <span className="weather-metric-value">{weather.windSpeed.toFixed(1)} km/h</span>
                    </div>
                    <div className="weather-metric">
                        <span className="weather-metric-label">Clouds</span>
                        <span className="weather-metric-value">{Math.round(weather.cloudCover)}%</span>
                    </div>
                    {weather.precipitation > 0 && (
                        <div className="weather-metric">
                            <span className="weather-metric-label">Precip.</span>
                            <span className="weather-metric-value">{weather.precipitation.toFixed(1)} mm</span>
                        </div>
                    )}
                </div>

                {(onRefresh || (isOwner && onConfigure)) && (
                    <div className="weather-card-actions">
                        {onRefresh && (
                            <button
                                type="button"
                                className="weather-action-btn"
                                onClick={onRefresh}
                                disabled={refreshing}
                            >
                                {refreshing ? "Refreshing…" : "Refresh"}
                            </button>
                        )}
                        {isOwner && onConfigure && (
                            <button type="button" className="weather-action-btn" onClick={onConfigure}>
                                Change
                            </button>
                        )}
                    </div>
                )}
            </div>
        </div>
    );
}

export default WeatherCard;
