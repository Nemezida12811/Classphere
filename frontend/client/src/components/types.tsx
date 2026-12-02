export type RoomMetrics = {
    comfortIndex?: number;
    temperature?: number;
    humidity?: number;
    co2?: number;
    lighting?: number;
    noise?: number;
};

export type PlaceSuggestion = {
    name: string;
    street?: string | null;
    district?: string | null;
    city?: string | null;
    admin1?: string | null;
    country?: string | null;
    countryCode?: string | null;
    category?: string | null;
    label: string;
    latitude: number;
    longitude: number;
    timezone?: string | null;
};

export type LocationGeoInput = {
    address?: string | null;
    latitude?: number | null;
    longitude?: number | null;
    timezone?: string | null;
};

export type LocationWeather = {
    temperature: number;
    apparentTemperature?: number | null;
    humidity: number;
    precipitation: number;
    rain: number;
    cloudCover: number;
    windSpeed: number;
    weatherCode: number;
    condition: string;
    isDay: boolean;
    isRaining: boolean;
    isSnowing: boolean;
    isStorm: boolean;
    fetchedAt: string;
    stale?: boolean;
    units?: {
        temperature: string;
        humidity: string;
        windSpeed: string;
        precipitation: string;
        cloudCover: string;
    };
};

export type RecommendationItem = {
    id: number;
    priority: 'low' | 'medium' | 'high';
    type: string;
    message: string;
    reason: string;
};

export type Room = {
    id: string;
    name: string;
    location: Location;
    deviceId?: string;
    hideRoom: boolean;
    metrics?: RoomMetrics;
};

export type User = {
    id: string;
    username: string;
    email?: string;
    role?: string;
};

export type Location = {
    id: string;
    name: string;
    adminId: string; // Changed from authorId to adminId
    userIds?: string[];
    deviceIds?: string[];
    address?: string | null;
    latitude?: number | null;
    longitude?: number | null;
    timezone?: string | null;
    weather?: LocationWeather | null;
    createdAt?: string;
    rooms?: Room[]; // This can stay for your UI logic
};
