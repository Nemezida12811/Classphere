import "./forms.css";
import BigButton from "./BigButton";
import PlacePicker from "./PlacePicker.tsx";
import { useState } from "react";
import type { Location, LocationGeoInput } from "./types";

type FormEditLocationProps = {
    location: Location;
    onSave: (updatedLocation: Partial<Location>) => void;
};

function FormEditLocation({ location, onSave }: FormEditLocationProps) {
    const [locationName, setLocationName] = useState(location.name || "");
    const [geo, setGeo] = useState<LocationGeoInput>({
        address: location.address || "",
        latitude: location.latitude ?? null,
        longitude: location.longitude ?? null,
        timezone: location.timezone ?? null,
    });

    const handleSubmit = () => {
        const updatedLocation: Partial<Location> = {
            name: locationName,
            address: geo.address?.trim() || "",
            latitude: geo.latitude ?? null,
            longitude: geo.longitude ?? null,
            timezone: geo.timezone ?? null,
        };

        console.log("Updated location:", updatedLocation);
        onSave?.(updatedLocation);
    };

    return (
        <div className="page">
            <div className="login-card" style={{ width: 430 }}>
                <h2 className="title">Location settings</h2>
                <h3 className="subtitle">Update name and exact school address for weather</h3>

                <input
                    type="text"
                    placeholder="Location Name"
                    className="input"
                    value={locationName}
                    onChange={(e) => setLocationName(e.target.value)}
                />

                <PlacePicker value={geo} onChange={setGeo} />

                <BigButton text="Save changes" onClick={handleSubmit} />
            </div>
        </div>
    );
}

export default FormEditLocation;
