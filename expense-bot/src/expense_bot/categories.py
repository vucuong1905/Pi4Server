"""Expense categories and default Vietnamese merchant rules."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CategoryInfo:
    """Display metadata for a spending category."""

    key: str
    emoji: str
    label: str

    @property
    def display(self) -> str:
        return f"{self.emoji} {self.label}"


CATEGORIES: tuple[CategoryInfo, ...] = (
    CategoryInfo("an_uong", "🍜", "Ăn uống"),
    CategoryInfo("sieu_thi", "🏪", "Siêu thị & Tiện lợi"),
    CategoryInfo("di_chuyen", "🚗", "Di chuyển"),
    CategoryInfo("mua_sam", "🛒", "Mua sắm"),
    CategoryInfo("hoa_don", "🧾", "Hóa đơn & Định kỳ"),
    CategoryInfo("giai_tri", "🎬", "Giải trí"),
    CategoryInfo("suc_khoe", "💊", "Sức khỏe"),
    CategoryInfo("phi_ngan_hang", "🏦", "Phí ngân hàng"),
    CategoryInfo("khac", "📦", "Khác"),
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
# Ordered loosely; runtime matching always picks longest matching pattern within priority tier.
DEFAULT_MERCHANT_RULES: list[tuple[str, str, str]] = [
    # Siêu thị & Tiện lợi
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
    # Ăn uống
    ("GRABFOOD", "GrabFood", "an_uong"),
    ("SHOPEEFOOD", "ShopeeFood", "an_uong"),
    ("BEFOOD", "beFood", "an_uong"),
    ("HIGHLANDS", "Highlands Coffee", "an_uong"),
    ("STARBUCKS", "Starbucks", "an_uong"),
    ("PHUC LONG", "Phúc Long", "an_uong"),
    ("KATINAT", "Katinat", "an_uong"),
    ("THE COFFEE HOUSE", "The Coffee House", "an_uong"),
    ("MIXUE", "Mixue", "an_uong"),
    ("KOI THE", "KOI Thé", "an_uong"),
    ("GONG CHA", "Gong Cha", "an_uong"),
    ("MCDONALD", "McDonald's", "an_uong"),
    ("KFC", "KFC", "an_uong"),
    ("LOTTERIA", "Lotteria", "an_uong"),
    ("JOLLIBEE", "Jollibee", "an_uong"),
    ("PIZZA 4P", "Pizza 4P's", "an_uong"),
    # Di chuyển
    ("GRAB", "Grab", "di_chuyen"),
    ("XANH SM", "Xanh SM", "di_chuyen"),
    ("XANHSM", "Xanh SM", "di_chuyen"),
    ("PETROLIMEX", "Petrolimex", "di_chuyen"),
    ("PVOIL", "PVOIL", "di_chuyen"),
    ("VETC", "VETC", "di_chuyen"),
    ("EPASS", "ePass", "di_chuyen"),
    # Mua sắm
    ("SHOPEE", "Shopee", "mua_sam"),
    ("LAZADA", "Lazada", "mua_sam"),
    ("TIKI", "Tiki", "mua_sam"),
    ("UNIQLO", "Uniqlo", "mua_sam"),
    ("ZARA", "Zara", "mua_sam"),
    ("TIKTOK SHOP", "TikTok Shop", "mua_sam"),
    # Hóa đơn & Định kỳ
    ("NETFLIX", "Netflix", "hoa_don"),
    ("SPOTIFY", "Spotify", "hoa_don"),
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
    # Giải trí
    ("CGV", "CGV", "giai_tri"),
    ("LOTTE CINEMA", "Lotte Cinema", "giai_tri"),
    ("GALAXY CINEMA", "Galaxy Cinema", "giai_tri"),
    ("STEAM", "Steam", "giai_tri"),
    # Sức khỏe
    ("LONG CHAU", "Nhà thuốc Long Châu", "suc_khoe"),
    ("PHARMACITY", "Pharmacity", "suc_khoe"),
    ("AN KHANG", "Nhà thuốc An Khang", "suc_khoe"),
    ("VINMEC", "Vinmec", "suc_khoe"),
]
