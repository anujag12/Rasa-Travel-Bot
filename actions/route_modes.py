"""Which of train, car and flight are realistic for a route.

Rules of thumb, not a road and rail map: flying is always possible; train and car need a land connection
(same continent, no island in between) and a sensible distance.
"""

from typing import Any, Dict, List, Optional, Text, Tuple

from .config import CAR_MAX_KM, CURATED_PLACES, ISLAND_COUNTRIES, TRAIN_MAX_KM
from .services import place_info


def region_of(city: Text) -> Optional[Dict[Text, Text]]:
    """{"country": "de", "continent": "Europe"} for a city, or None if it cannot be found."""
    curated = CURATED_PLACES.get(city.strip().lower())
    if curated:
        return {"country": curated[0], "continent": curated[1]}
    return place_info(city)


def available_modes(
    origin: Text,
    destination: Text,
    origin_info: Optional[Dict[Text, Any]],
    destination_info: Optional[Dict[Text, Any]],
    distance_km: float,
) -> Tuple[List[Text], Text]:
    """Return (modes in display order, a note explaining what was left out - empty if nothing was).

    Without place information only the distance limits apply, so a failed lookup never blocks a mode.
    """
    no_link = ""
    if origin_info and destination_info:
        o_country, d_country = origin_info.get("country"), destination_info.get("country")
        o_continent, d_continent = origin_info.get("continent"), destination_info.get("continent")
        if o_continent and d_continent and o_continent != d_continent:
            no_link = "they are on different continents"
        elif o_country != d_country and (o_country in ISLAND_COUNTRIES or d_country in ISLAND_COUNTRIES):
            no_link = "there is no train or road link between them"

    modes = []
    if not no_link and distance_km <= TRAIN_MAX_KM:
        modes.append("train")
    if not no_link and distance_km <= CAR_MAX_KM:
        modes.append("car")
    modes.append("flight")

    km = round(distance_km)
    if no_link:
        note = f"Only flying is realistic between {origin} and {destination}: {no_link}."
    elif "train" not in modes:
        note = f"Only flying is realistic for {km} km: that is too far for a train or a car."
    elif "car" not in modes:
        note = f"Car isn't shown: {km} km is too far to drive."
    else:
        note = ""
    return modes, note
