"""Expense categories and default Vietnamese merchant rules aligned with VPBank Z JCB."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CategoryInfo:
    """Display metadata for a spending category."""

    key: str
    emoji: str
    label: str
    description: str = ""

    @property
    def display(self) -> str:
        return f"{self.emoji} {self.label}"


CATEGORIES: tuple[CategoryInfo, ...] = (
    CategoryInfo(
        "an_uong",
        "🍜",
        "Ăn uống",
        "Nhà hàng, quán ăn, cafe, quán bar, tiệm bánh (MCC 5811/5812/5813/5921/5462 — hoàn 15%)",
    ),
    CategoryInfo(
        "sieu_thi",
        "🏪",
        "Siêu thị & Tiện lợi",
        "Siêu thị, cửa hàng tiện lợi, tạp hóa (0% hoàn tiền)",
    ),
    CategoryInfo(
        "di_chuyen",
        "🚗",
        "Di chuyển & Đặt đồ ăn",
        "Gọi xe Grab/Be/Xanh SM/taxi, đặt đồ ăn GrabFood/ShopeeFood/BeFood, fast food KFC/McDonald's/Lotteria/Jollibee (MCC 4121/5814 — hoàn 15%)",
    ),
    CategoryInfo(
        "mua_sam",
        "🛒",
        "Mua sắm",
        "TMĐT, thời trang, bán lẻ (0% hoàn tiền)",
    ),
    CategoryInfo(
        "hoa_don",
        "🧾",
        "Hóa đơn & Định kỳ",
        "Điện, nước, Internet, viễn thông, xăng dầu, cầu đường, phần mềm/cloud (0% hoàn tiền)",
    ),
    CategoryInfo(
        "giai_tri",
        "🎬",
        "Giải trí & Fitness",
        "Rạp chiếu phim, nhạc/game trực tuyến, phòng gym/fitness club (MCC 5734/5735/7832/7997 — hoàn 15%)",
    ),
    CategoryInfo(
        "suc_khoe",
        "💊",
        "Sức khỏe",
        "Nhà thuốc, bệnh viện, phòng khám (0% hoàn tiền)",
    ),
    CategoryInfo(
        "phi_ngan_hang",
        "🏦",
        "Phí ngân hàng",
        "Phí thường niên, phí ngoại tệ, lãi suất (0% hoàn tiền)",
    ),
    CategoryInfo(
        "khac",
        "📦",
        "Khác",
        "Giao dịch không thuộc các nhóm trên (0% hoàn tiền)",
    ),
)

CATEGORY_MAP: dict[str, CategoryInfo] = {c.key: c for c in CATEGORIES}
VALID_CATEGORY_KEYS: frozenset[str] = frozenset(CATEGORY_MAP.keys())


def get_category(key: str) -> CategoryInfo:
    """Return CategoryInfo for key, falling back to 'khac'."""
    return CATEGORY_MAP.get(key, CATEGORY_MAP["khac"])


def format_category(key: str) -> str:
    """Return formatted '<emoji> <label>' string."""
    return get_category(key).display


# (pattern_upper, merchant_alias, category_key)
# Aligned with VPBank Z JCB MCC groups; runtime matching picks longest pattern within priority tier.
DEFAULT_MERCHANT_RULES: list[tuple[str, str, str]] = [
    # Siêu thị & Tiện lợi (0%)
    ("GS25", "GS25", "sieu_thi"),
    ("WM+", "WinMart+", "sieu_thi"),
    ("WINMART", "WinMart", "sieu_thi"),
    ("CIRCLE K", "Circle K", "sieu_thi"),
    ("7-ELEVEN", "7-Eleven", "sieu_thi"),
    ("FAMILYMART", "FamilyMart", "sieu_thi"),
    ("MINISTOP", "Ministop", "sieu_thi"),
    ("AEON", "AEON", "sieu_thi"),
    ("BACH HOA XANH", "Bách Hóa Xanh", "sieu_thi"),
    ("COOPMART", "Co.opmart", "sieu_thi"),
    ("BIG C", "GO! / Big C", "sieu_thi"),
    ("LOTTE MART", "Lotte Mart", "sieu_thi"),
    # Ăn uống (MCC 5811/5812/5813/5921/5462 — hoàn 15%)
    ("HIGHLANDS", "Highlands Coffee", "an_uong"),
    ("STARBUCKS", "Starbucks", "an_uong"),
    ("PHUC LONG", "Phúc Long", "an_uong"),
    ("KATINAT", "Katinat", "an_uong"),
    ("THE COFFEE HOUSE", "The Coffee House", "an_uong"),
    ("MIXUE", "Mixue", "an_uong"),
    ("KOI THE", "KOI Thé", "an_uong"),
    ("GONG CHA", "Gong Cha", "an_uong"),
    ("PIZZA 4P", "Pizza 4P's", "an_uong"),
    ("TOUS LES JOURS", "Tous les Jours", "an_uong"),
    ("PARIS BAGUETTE", "Paris Baguette", "an_uong"),
    # Di chuyển & Đặt đồ ăn (MCC 4121/5814 — hoàn 15%)
    ("GRABFOOD", "GrabFood", "di_chuyen"),
    ("SHOPEEFOOD", "ShopeeFood", "di_chuyen"),
    ("BEFOOD", "beFood", "di_chuyen"),
    ("GRAB", "Grab", "di_chuyen"),
    ("XANH SM", "Xanh SM", "di_chuyen"),
    ("XANHSM", "Xanh SM", "di_chuyen"),
    ("MAI LINH", "Taxi Mai Linh", "di_chuyen"),
    ("VINASUN", "Taxi Vinasun", "di_chuyen"),
    ("BE BIKE", "beBike", "di_chuyen"),
    ("BE CAR", "beCar", "di_chuyen"),
    ("MCDONALD", "McDonald's", "di_chuyen"),
    ("KFC", "KFC", "di_chuyen"),
    ("LOTTERIA", "Lotteria", "di_chuyen"),
    ("JOLLIBEE", "Jollibee", "di_chuyen"),
    ("BURGER KING", "Burger King", "di_chuyen"),
    ("POPEYES", "Popeyes", "di_chuyen"),
    ("TEXAS CHICKEN", "Texas Chicken", "di_chuyen"),
    ("DOMINO", "Domino's Pizza", "di_chuyen"),
    ("PIZZA HUT", "Pizza Hut", "di_chuyen"),
    # Mua sắm (0%)
    ("SHOPEE", "Shopee", "mua_sam"),
    ("LAZADA", "Lazada", "mua_sam"),
    ("TIKI", "Tiki", "mua_sam"),
    ("UNIQLO", "Uniqlo", "mua_sam"),
    ("ZARA", "Zara", "mua_sam"),
    ("TIKTOK SHOP", "TikTok Shop", "mua_sam"),
    # Hóa đơn & Định kỳ (0% — bao gồm xăng dầu & thu phí không dừng không thuộc MCC 4121/5814)
    ("PETROLIMEX", "Petrolimex", "hoa_don"),
    ("PVOIL", "PVOIL", "hoa_don"),
    ("VETC", "VETC", "hoa_don"),
    ("EPASS", "ePass", "hoa_don"),
    ("YOUTUBE", "YouTube", "hoa_don"),
    ("APPLE.COM/BILL", "Apple", "hoa_don"),
    ("GOOGLE", "Google", "hoa_don"),
    ("OPENAI", "OpenAI", "hoa_don"),
    ("CHATGPT", "ChatGPT", "hoa_don"),
    ("ICLOUD", "iCloud", "hoa_don"),
    ("FPT", "FPT", "hoa_don"),
    ("VIETTEL", "Viettel", "hoa_don"),
    ("VNPT", "VNPT", "hoa_don"),
    ("EVN", "EVN Điện lực", "hoa_don"),
    # Giải trí & Fitness (MCC 5734/5735/7832/7997 — hoàn 15%)
    ("NETFLIX", "Netflix", "giai_tri"),
    ("SPOTIFY", "Spotify", "giai_tri"),
    ("APPLE MUSIC", "Apple Music", "giai_tri"),
    ("PLAYSTATION", "PlayStation", "giai_tri"),
    ("NINTENDO", "Nintendo", "giai_tri"),
    ("CGV", "CGV", "giai_tri"),
    ("LOTTE CINEMA", "Lotte Cinema", "giai_tri"),
    ("GALAXY CINEMA", "Galaxy Cinema", "giai_tri"),
    ("BHD STAR", "BHD Star", "giai_tri"),
    ("BETA CINEMAS", "Beta Cinemas", "giai_tri"),
    ("STEAM", "Steam", "giai_tri"),
    ("CALIFORNIA FITNESS", "California Fitness", "giai_tri"),
    ("ELITE FITNESS", "Elite Fitness", "giai_tri"),
    ("CITIGYM", "Citigym", "giai_tri"),
    ("CITYGYM", "CityGym", "giai_tri"),
    ("FIT24", "Fit24", "giai_tri"),
    ("SWEQUITY", "Swequity", "giai_tri"),
    ("THE NEW GYM", "The New Gym", "giai_tri"),
    # Sức khỏe (0%)
    ("LONG CHAU", "Nhà thuốc Long Châu", "suc_khoe"),
    ("PHARMACITY", "Pharmacity", "suc_khoe"),
    ("AN KHANG", "Nhà thuốc An Khang", "suc_khoe"),
    ("VINMEC", "Vinmec", "suc_khoe"),
]
