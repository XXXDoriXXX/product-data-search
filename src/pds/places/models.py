from pydantic import BaseModel, Field, model_validator

MAX_PLACES = 100


OPENSTREETMAP = "openstreetmap"
OVERTURE = "overture"


class PlacesRequest(BaseModel):
    query: str = Field(min_length=2, max_length=200, description="What to find, e.g. 'піца' or 'шиномонтаж'")
    city: str | None = Field(default=None, min_length=2, max_length=100, description="City or village")
    country: str = Field(default="UA", pattern="^[A-Za-z]{2}$", description="Two-letter country code")
    language: str = Field(default="uk", pattern="^[A-Za-z]{2}$", description="Two-letter language code")
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)
    radius_km: float | None = Field(
        default=None,
        gt=0,
        le=50,
        description="Search radius around lat/lng, or how far to look for neighbours of the city",
    )
    limit: int = Field(default=20, ge=1, le=MAX_PLACES)

    @model_validator(mode="after")
    def needs_somewhere(self) -> "PlacesRequest":
        if (self.lat is None) != (self.lng is None):
            raise ValueError("lat and lng go together")
        if self.city is None and self.lat is None:
            raise ValueError("city or lat and lng are required")
        return self


class Place(BaseModel):
    name: str
    address: str | None = None
    city: str | None = None
    lat: float | None = None
    lng: float | None = None
    phone: str | None = None
    website: str | None = None
    instagram: str | None = None
    facebook: str | None = None
    rating: float | None = None
    rating_count: int | None = None
    opening_hours: str | None = None
    category: str | None = None
    map_url: str | None = None
    distance_km: float | None = Field(
        default=None,
        description="Set for places outside the requested city, and for every place when lat/lng are given",
    )
    matches_query: bool = Field(
        default=True,
        description="False for a related place, e.g. a cafe for 'піца', shown when few places match",
    )
    source: str = Field(description="openstreetmap, overture, google_maps or web")
    source_urls: list[str] = Field(default_factory=list)


class FoundCity(BaseModel):
    name: str
    region: str | None = None
    lat: float
    lng: float
    other_regions: list[str] = Field(
        default_factory=list,
        description="Regions with another town of the same name; ask for 'name, region' to get that one",
    )


class PlacesAnswer(BaseModel):
    query: PlacesRequest
    city_found: FoundCity | None = Field(default=None, description="The town the places were searched in")
    places: list[Place]
    partial: bool = Field(description="True when a source failed or was too slow, so places may be missing")
    errors: dict[str, str] = Field(default_factory=dict)
    timings_ms: dict[str, int] = Field(default_factory=dict)
    attribution: str | None = None
    note: str
    served_from_cache: bool = False
    total_cost_usd: float
    trace_id: str
