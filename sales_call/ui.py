from .content import PERSONALITIES

INDEX_TEMPLATE = "index.html"


def build_index_context():
    personalities_data = {}
    for key, value in PERSONALITIES.items():
        personalities_data[key] = {
            "name": value["name"],
            "emoji": value["emoji"],
            "stone_hindi": value["stone_hindi"],
            "stone_english": value["stone_english"],
            "planet": value["planet"],
            "color": value["color"],
            "description": value["description"],
            "difficulty": value["difficulty"],
            "budget": value["budget"],
        }

    return {"personalities_data": personalities_data}
