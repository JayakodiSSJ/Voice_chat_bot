// Voice languages: English (GB) and Sinhala (LK) only. Choosing one up front lets the server skip
// automatic language detection, which saves time on every turn and avoids mixing languages up.
export const VOICE_LANGUAGES = {
  en: { code: "en", bcp47: "en-US", nativeLabel: "English", flag: "🇬🇧", badge: "GB" },
  si: { code: "si", bcp47: "si-LK", nativeLabel: "සිංහල", flag: "🇱🇰", badge: "LK" },
};

export default VOICE_LANGUAGES;
