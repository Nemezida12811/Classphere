import './forms.css';
import BigButton from "./BigButton.tsx";
import PlacePicker from "./PlacePicker.tsx";
import type { LocationGeoInput } from "./types.tsx";
import { useState } from "react";

type FormLocationLoggedProps = {
    onJoinClick?: (id: string) => void;
    onCreateClick?: (name: string, geo: LocationGeoInput) => void;
};

function FormLocationLogged({ onJoinClick, onCreateClick }: FormLocationLoggedProps) {
    const [accessId, setAccessId] = useState("");
    const [locationName, setLocationName] = useState("");
    const [geo, setGeo] = useState<LocationGeoInput>({
        address: "",
        latitude: null,
        longitude: null,
        timezone: null,
    });

    return (
        <div className="page">
            <div className="login-card" style={{ width: 430 }}>
                <h2 className="title">Join location</h2>
                <h3 className="subtitle">Enter the access ID to join an existing location</h3>

                <input
                    type="text"
                    placeholder="Access ID"
                    className="input"
                    value={accessId}
                    onChange={(e) => setAccessId(e.target.value)}
                />

                <BigButton text="Join" onClick={() => onJoinClick?.(accessId)} />
            </div>
            <h2 className="title" style={{ fontSize: 26 }}> or </h2>

            <div className="login-card" style={{ width: 430 }}>
                <h2 className="title">Create new location</h2>
                <h3 className="subtitle">For adding your own devices and rooms</h3>

                <input
                    type="text"
                    placeholder="Location Name (e.g. TUKE Main Building)"
                    className="input"
                    value={locationName}
                    onChange={(e) => setLocationName(e.target.value)}
                />

                <PlacePicker value={geo} onChange={setGeo} />

                <BigButton text="Create" onClick={() => onCreateClick?.(locationName, geo)} />
            </div>
        </div>
    );
}

export default FormLocationLogged;
