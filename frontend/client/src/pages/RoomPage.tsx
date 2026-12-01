import HeaderLogged from "../components/HeaderLogged";
import HeaderUnlogged from "../components/HeaderUnlogged";
import Footer from "../components/Footer";
import BackButton from "../components/BackButton";
import SmallButton from "../components/SmallButton";
import RoomBig from "../components/RoomBig";
import ParameterCard from "../components/ParameterCard";
import HistoryChart from "../components/HistoryChart";
import WeatherCard from "../components/WeatherCard";
import type { User, Room, RecommendationItem, LocationWeather } from "../components/types.tsx";
import "../components/RoomPage.css";
import "../components/WeatherCard.css";
import infoIcon from "../assets/info.svg";
import { useNavigate } from "react-router-dom";
import { locationApi } from "../newRestApiService.tsx";

type RoomPageProps = {
    user?: User | null;
    room: Room;
    advice?: RecommendationItem[];
    weather?: LocationWeather | null;
    onLogout: () => void
};

function RoomPage({ user, room, advice, weather, onLogout }: RoomPageProps) {
    const isAuthor = Boolean(user && user.id === room.location.adminId);

    const navigate = useNavigate();
    const metricsList = room.metrics;

    const isDataMissing = !metricsList || [
        metricsList.temperature,
        metricsList.humidity,
        metricsList.co2,
        metricsList.lighting,
        metricsList.noise
    ].some(val => val === undefined || val === null);

    const formatValue = (value: number | undefined): string | number => {
        return (value !== undefined && value !== null) ? value : "-";
    };

    const getDefaultAdvice = () => {
        if (isDataMissing) {
            return "Some sensor data is missing. Please check the device connection for a complete comfort analysis.";
        }
        return "The room environment is currently optimal. No improvements needed.";
    };

    const handleDelete = async () => {
        const confirmed = window.confirm(
            `Are you sure you want to delete "${room.name}"? This will remove all associated and data.`
        );

        if (confirmed && user) {
            const token = localStorage.getItem('token');
            try {
                await locationApi.removeDevice(room.location.id, room.id, token || "");

                alert("Room deleted successfully.");
                navigate(`/locations/${room.location.id}`);
            } catch (error: unknown) {
                alert(error instanceof Error ? error.message : "Failed to delete room.");
            }
        }
    };

    const activeWeather = weather ?? room.location.weather ?? null;

    return (
        <div className="room-page">
            {user ? <HeaderLogged username={user.username} onLogout={onLogout}
                                  onLogoClick={() => navigate('/locations')} /> :
                <HeaderUnlogged onLoginClick={() => navigate('/login')}
                                onLogoClick={() => navigate('/locations')} />}

            <main className="room-content">
                <BackButton text={room.location.name} transparent
                            onClick={() => navigate(`/locations/${room.location.id}`)} />

                <div className="room-header">
                    <h1 className="room-title">{room.name}</h1>
                    {isAuthor && (
                        <div className="actions">
                            <SmallButton text="Edit room" image="pencil"
                                         onClick={() => navigate(`/locations/${room.location.id}/${room.id}/edit`)} />
                            <SmallButton text="Delete room" image="cross" onClick={handleDelete} />
                        </div>
                    )}
                </div>

                <WeatherCard
                    address={room.location.address}
                    latitude={room.location.latitude}
                    longitude={room.location.longitude}
                    weather={activeWeather}
                    compact
                    isOwner={isAuthor}
                    onConfigure={() => navigate(`/locations/${room.location.id}/edit`)}
                />

                <div className="comfort-section">
                    <RoomBig comfortIndex={room.metrics?.comfortIndex ?? "-"}
                             isHidden={room.hideRoom}
                             isOwner={isAuthor}
                             locationId={room.location.id}
                             roomId={room.id} />

                    <div className="advice-container">
                        <div className="advice-header">
                            <img src={infoIcon} alt="info" />
                            <h2>How to improve comfort:</h2>
                        </div>
                        <ul className="advice-list">
                            {advice && advice.length > 0 ? (
                                advice.map((item) => (
                                    <li key={item.id} className="advice-item">
                                        <div>{item.message}</div>
                                        {item.reason && (
                                            <div className="advice-reason">{item.reason}</div>
                                        )}
                                    </li>
                                ))
                            ) : (
                                <li>{getDefaultAdvice()}</li>
                            )}
                        </ul>
                    </div>
                </div>

                <section className="parameters-section">
                    <h3 className="section-label">Other parameters:</h3>
                    <div className="parameters-grid">
                        <ParameterCard
                            label="Temperature"
                            value={formatValue(room.metrics?.temperature)}
                            unit="°C"
                        />
                        <ParameterCard
                            label="Humidity"
                            value={formatValue(room.metrics?.humidity)}
                            unit="%"
                        />
                        <ParameterCard
                            label="CO₂"
                            value={formatValue(room.metrics?.co2)}
                            unit=" ppm"
                        />
                        <ParameterCard
                            label="Lighting"
                            value={formatValue(room.metrics?.lighting)}
                            unit=" lx"
                        />
                        <ParameterCard
                            label="Noise"
                            value={formatValue(room.metrics?.noise)}
                            unit=" dB"
                        />
                    </div>
                </section>

                <HistoryChart deviceId={room.id} />
            </main>

            <Footer />
        </div>
    );
}

export default RoomPage;
