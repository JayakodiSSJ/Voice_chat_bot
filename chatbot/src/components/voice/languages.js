// Voice languages. "Auto" (the default) detects English or Sinhala from each spoken turn and
// answers in that language; Sinhala mixed with English (Singlish) counts as Sinhala. English (GB)
// and Sinhala (LK) lock the conversation to one language and skip detection.
export const VOICE_LANGUAGES = {
  auto: { code: "auto", bcp47: null, nativeLabel: "Auto (English / සිංහල)", flag: "", badge: "Auto" },
  en: { code: "en", bcp47: "en-US", nativeLabel: "English", flag: "🇬🇧", badge: "GB" },
  si: { code: "si", bcp47: "si-LK", nativeLabel: "සිංහල", flag: "🇱🇰", badge: "LK" },
};

export default VOICE_LANGUAGES;
