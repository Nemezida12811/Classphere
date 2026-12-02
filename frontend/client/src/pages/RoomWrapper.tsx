import { useParams } from 'react-router-dom';
import type { LocationWeather, RecommendationItem, Room, User } from "../components/types.tsx";
import RoomPage from "./RoomPage.tsx";
import { useEffect, useState } from "react";
import { comfortApi, locationApi } from "../newRestApiService.tsx";


function RoomWrapper({ user, onLogout }: { user: User | null, onLogout: () => void }) {
    const { locationId, roomId } = useParams<{ locationId: string; roomId: string }>();
    const [roomData, setRoomData] = useState<Room | null>(null);
    const [recommendations, setRecommendations] = useState<RecommendationItem[]>([]);
    const [weather, setWeather] = useState<LocationWeather | null>(null);
    const [isLoading, setIsLoading] = useState(true);

    useEffect(() => {
        const fetchRoomData = async () => {
            const token = localStorage.getItem('token') || "";
            if (!locationId || !roomId) return;

            try {
                setIsLoading(true);

                const [locData, sensorData, comfortData, recData] = await Promise.all([
                    locationApi.get(locationId, token),
                    comfortApi.getLatestSensors(roomId, token, locationId),
                    comfortApi.getComfortLevel(roomId, token),
                    comfortApi.getRecommendations(roomId, token, locationId)
                ]);

                const room: Room = {
                    id: roomId,
                    name: sensorData.name || `Room ${roomId.substring(0, 5)}`,
                    hideRoom: sensorData.hidden,
                    location: {
                        id: locationId,
                        name: locData.name,
                        adminId: locData.adminId,
                        address: recData.locationAddress ?? locData.address ?? null,
                        latitude: locData.latitude ?? null,
                        longitude: locData.longitude ?? null,
                        timezone: locData.timezone ?? null,
                        weather: recData.weather ?? locData.weather ?? null,
                    },
                    metrics: {
                        comfortIndex: comfortData.comfortPercentage,
                        temperature: sensorData.latestReading?.temperature,
                        humidity: sensorData.latestReading?.humidity,
                        co2: sensorData.latestReading?.gas,
                        lighting: sensorData.latestReading?.light,
                        noise: sensorData.latestReading?.sound,
                    }
                };

                setRoomData(room);
                setRecommendations(recData.recommendations || []);
                setWeather(recData.weather ?? locData.weather ?? null);

            } catch (err) {
                console.error("Failed to fetch room details:", err);
            } finally {
                setIsLoading(false);
            }
        };

        fetchRoomData();
    }, [locationId, roomId]);

    if (isLoading) return <div className="loading-screen">Loading room data...</div>;
    if (!roomData) return <div className="error">Room not found.</div>;

    return (
        <RoomPage
            user={user}
            room={roomData}
            advice={recommendations}
            weather={weather}
            onLogout={onLogout}
        />
    );
}

export default RoomWrapper;
