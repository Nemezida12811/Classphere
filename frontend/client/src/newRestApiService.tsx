import type {
    LocationGeoInput,
    LocationWeather,
    PlaceSuggestion,
    RecommendationItem,
} from "./components/types.tsx";

export const API_BASE_URL = import.meta.env.DEV
    ? ''
    : (import.meta.env.VITE_API_URL || 'http://localhost:3001');

export const API_ENDPOINTS = {
    AUTH: {
        REGISTER: `${API_BASE_URL}/api/auth/register`,
        LOGIN: `${API_BASE_URL}/api/auth/login`,
        LOGOUT: `${API_BASE_URL}/api/auth/logout`,
        ME: `${API_BASE_URL}/api/auth/me`,
    },


    COMFORT: {
        LEVEL: (audienceId: string) => `${API_BASE_URL}/api/comfort/${audienceId}`,
        RECOMMENDATIONS: (audienceId: string) => `${API_BASE_URL}/api/comfort/${audienceId}/recommendations`,
        SENSORS: (deviceId: string) => `${API_BASE_URL}/api/comfort/${deviceId}/sensors`,
        HISTORY: (deviceId: string) => `${API_BASE_URL}/api/comfort/${deviceId}/history`,
    },

    LOCATIONS: {
        BASE: `${API_BASE_URL}/api/locations`,
        BY_ID: (id: string) => `${API_BASE_URL}/api/locations/${id}`,
        WEATHER: (id: string, refresh?: boolean) =>
            `${API_BASE_URL}/api/locations/${id}/weather${refresh ? '?refresh=true' : ''}`,
        USERS: (id: string) => `${API_BASE_URL}/api/locations/${id}/users`,
        REMOVE_USER: (id: string, userId: string) => `${API_BASE_URL}/api/locations/${id}/users/${userId}`,
        DEVICES: (id: string) => `${API_BASE_URL}/api/locations/${id}/devices`,
        REMOVE_DEVICE: (id: string, deviceId: string) => `${API_BASE_URL}/api/locations/${id}/devices/${deviceId}`,
    },

    WEATHER: {
        SEARCH: (query: string, limit = 5) =>
            `${API_BASE_URL}/api/weather/search?q=${encodeURIComponent(query)}&limit=${limit}`,
        REVERSE: (lat: number, lon: number) =>
            `${API_BASE_URL}/api/weather/reverse?lat=${encodeURIComponent(lat)}&lon=${encodeURIComponent(lon)}`,
    },
};

// === AUTH API ===
export const authApi = {
    register(data: { username: string; email: string; password: string; }) {
        return request<{
            message: string;
            token: string;
            user: {
                id: string;
                username: string;
                email: string;
                role: string;
            };
        }>(API_ENDPOINTS.AUTH.REGISTER, 'POST', data);
    },

    login(data: { email: string; password: string; }) {
        return request<{
            message: string;
            token: string;
            user: {
                id: string;
                username: string;
                email: string;
                role: string;
                createdAt: string;
            };
        }>(API_ENDPOINTS.AUTH.LOGIN, 'POST', data);
    },

    logout(token: string) {
        return request<{ message: string }>(API_ENDPOINTS.AUTH.LOGOUT, 'POST', undefined, token);
    },

    me(token: string) {
        return request<{
            id: string;
            username: string;
            email: string;
            role: string;
            ownedLocationIds: string[];
            accessibleLocationIds: string[];
            createdAt: string;
        }>(API_ENDPOINTS.AUTH.ME, 'GET', undefined, token);
    },
};

// === HISTORY TYPES ===
export type HistoryMetric = 'temperature' | 'humidity' | 'gas' | 'light' | 'sound' | 'comfortIndex';

export type HistoryPoint = {
    timestamp: string;
    temperature: number;
    humidity: number;
    gas: number;
    light: number;
    sound: number;
    comfortIndex: number;
};

export type SensorHistory = {
    deviceId: string;
    from: string;
    to: string;
    count: number;
    bucketSeconds: number;
    units: Record<string, string> | null;
    stats: Partial<Record<Exclude<HistoryMetric, 'comfortIndex'>, { min: number; max: number; avg: number }>>;
    points: HistoryPoint[];
};

// === COMFORT API ===
export const comfortApi = {
    getComfortLevel(audienceId: string, token?: string) {
        return request<{
            audienceId: string;
            comfortPercentage: number;
            timestamp: string;
        }>(API_ENDPOINTS.COMFORT.LEVEL(audienceId), 'GET', undefined, token);
    },

    getRecommendations(audienceId: string, token?: string, locationId?: string) {
        const query = locationId ? `?locationId=${encodeURIComponent(locationId)}` : '';
        return request<{
            audienceId: string;
            recommendations: RecommendationItem[];
            weather?: LocationWeather | null;
            locationAddress?: string | null;
            generatedAt: string;
        }>(`${API_ENDPOINTS.COMFORT.RECOMMENDATIONS(audienceId)}${query}`, 'GET', undefined, token);
    },

    getLatestSensors(deviceId: string, token?: string, locationId?: string) {
        const query = locationId ? `?locationId=${encodeURIComponent(locationId)}` : '';
        return request<{
            deviceId: string;
            name: string;
            hidden: boolean;
            latestReading: {
                temperature: number;
                humidity: number;
                gas: number;
                light: number;
                sound: number;
                units: {
                    temperature: string;
                    humidity: string;
                    gas: string;
                    light: string;
                    sound: string;
                };
            };
            timestamp: string;
        }>(`${API_ENDPOINTS.COMFORT.SENSORS(deviceId)}${query}`, 'GET', undefined, token);
    },

    getHistory(deviceId: string, hours: number, points = 200, token?: string) {
        const query = new URLSearchParams({hours: String(hours), points: String(points)});
        return request<SensorHistory>(`${API_ENDPOINTS.COMFORT.HISTORY(deviceId)}?${query}`, 'GET', undefined, token);
    },

    getHistory(deviceId: string, hours: number, points = 200, token?: string) {
        const query = new URLSearchParams({hours: String(hours), points: String(points)});
        return request<SensorHistory>(`${API_ENDPOINTS.COMFORT.HISTORY(deviceId)}?${query}`, 'GET', undefined, token);
    },
};

// === LOCATION API ===
export type LocationApiRecord = {
    id: string;
    name: string;
    adminId: string;
    userIds: string[];
    deviceIds: string[];
    address?: string | null;
    latitude?: number | null;
    longitude?: number | null;
    timezone?: string | null;
    weather?: LocationWeather | null;
    createdAt: string;
};

export const locationApi = {
    create(data: { name: string } & LocationGeoInput, token: string) {
        return request<{
            id: string;
            name: string;
            adminId: string;
            address?: string | null;
            latitude?: number | null;
            longitude?: number | null;
            timezone?: string | null;
            weather?: LocationWeather | null;
        }>(API_ENDPOINTS.LOCATIONS.BASE, 'POST', data, token);
    },

    list(token: string) {
        return request<{
            created: LocationApiRecord[];
            joined: LocationApiRecord[];
        }>(API_ENDPOINTS.LOCATIONS.BASE, 'GET', undefined, token);
    },

    get(id: string, token?: string) {
        return request<LocationApiRecord>(API_ENDPOINTS.LOCATIONS.BY_ID(id), 'GET', undefined, token);
    },

    update(id: string, data: { name?: string } & LocationGeoInput, token: string) {
        return request<{
            message: string;
            name: string;
            address?: string | null;
            latitude?: number | null;
            longitude?: number | null;
            timezone?: string | null;
            weather?: LocationWeather | null;
        }>(API_ENDPOINTS.LOCATIONS.BY_ID(id), 'PATCH', data, token);
    },

    updateName(id: string, name: string, token: string) {
        return this.update(id, { name }, token);
    },

    getWeather(id: string, refresh = false, token?: string) {
        return request<{
            locationId: string;
            address?: string | null;
            latitude?: number | null;
            longitude?: number | null;
            timezone?: string | null;
            configured: boolean;
            weather: LocationWeather | null;
        }>(API_ENDPOINTS.LOCATIONS.WEATHER(id, refresh), 'GET', undefined, token);
    },

    delete(id: string, token: string) {
        return request<{ message: string }>(API_ENDPOINTS.LOCATIONS.BY_ID(id), 'DELETE', undefined, token);
    },

    addUser(id: string, targetUserId: string, token: string) {
        return request<{ message: string }>(API_ENDPOINTS.LOCATIONS.USERS(id), 'POST', { targetUserId }, token);
    },

    removeUser(id: string, targetUserId: string, token: string) {
        return request<{ message: string }>(API_ENDPOINTS.LOCATIONS.REMOVE_USER(id, targetUserId), 'DELETE', undefined, token);
    },

    addDevice(id: string, deviceId: string, name: string | undefined, token: string) {
        return request<{ message: string }>(API_ENDPOINTS.LOCATIONS.DEVICES(id), 'POST', { deviceId, name }, token);
    },

    hideDevice(id: string, deviceId: string, token: string) {
        return request<{ message: string }>(`${API_ENDPOINTS.LOCATIONS.DEVICES(id)}/${deviceId}/hide`, 'PATCH', undefined, token);
    },

    showDevice(id: string, deviceId: string, token: string) {
        return request<{ message: string }>(`${API_ENDPOINTS.LOCATIONS.DEVICES(id)}/${deviceId}/show`, 'PATCH', undefined, token);
    },

    removeDevice(id: string, deviceId: string, token: string) {
        return request<{ message: string }>(API_ENDPOINTS.LOCATIONS.REMOVE_DEVICE(id, deviceId), 'DELETE', undefined, token);
    }

};

// === WEATHER API ===
export const weatherApi = {
    searchPlaces(query: string, limit = 5, token?: string) {
        return request<{ results: PlaceSuggestion[] }>(
            API_ENDPOINTS.WEATHER.SEARCH(query, limit),
            'GET',
            undefined,
            token
        );
    },

    reverseGeocode(lat: number, lon: number, token?: string) {
        return request<PlaceSuggestion>(
            API_ENDPOINTS.WEATHER.REVERSE(lat, lon),
            'GET',
            undefined,
            token
        );
    },
};

// === HTTP helper ===
async function request<T>(url: string, method: 'GET' | 'POST' | 'PUT' | 'DELETE' | 'PATCH', body?: unknown, token?: string): Promise<T> {
    const res = await fetch(url, {
        method,
        headers: {
            'Content-Type': 'application/json',
            ...(token ? { Authorization: `Bearer ${token}` } : {}),
        },
        body: body ? JSON.stringify(body) : undefined,
    });

    if (!res.ok) {
        const error = await res.json().catch(() => null);
        const message = [error?.error, error?.message].find(
            (value): value is string => typeof value === 'string' && value.trim().length > 0
        );
        throw new Error(message || `API Error (${res.status})`);
    }

    const json = await res.json();
    return json.data as T;
}

// For testing uncomment the following lines, and run the file with "node restApiService.ts"

// (async () => {
//   const res = await comfortApi.getComfortLevel('pico-001');
//   console.log(res);
// })();
