import streamlit as st
import re, os, time, json, logging
from logging.handlers import RotatingFileHandler
import pandas as pd

# =============== LOGGING ===============
LOG_PATH = "finder.log"

def setup_logger():
    logger = logging.getLogger("finder")
    logger.setLevel(logging.DEBUG)
    logger.handlers.clear()

    fmt = logging.Formatter("%(asctime)s | %(levelname)s | %(message)s", "%Y-%m-%d %H:%M:%S")

    ch = logging.StreamHandler()
    ch.setLevel(logging.INFO)
    ch.setFormatter(fmt)
    logger.addHandler(ch)

    fh = RotatingFileHandler(LOG_PATH, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(fmt)
    logger.addHandler(fh)
    return logger

logger = setup_logger()

# Mémo log côté UI
if "ui_logs" not in st.session_state:
    st.session_state.ui_logs = []

def ui_log(msg, level="INFO"):
    # --- Redaction de clé éventuelle ---
    if isinstance(msg, str) and "AIza" in msg:
        msg = "[REDACTED_API_KEY]"
    line = f"{level} | {msg}"
    st.session_state.ui_logs.append(line)
    # garder la taille raisonnable
    if len(st.session_state.ui_logs) > 4000:
        st.session_state.ui_logs = st.session_state.ui_logs[-4000:]
    # console+fichier
    if level == "ERR":
        logger.error(msg)
    elif level == "WARN":
        logger.warning(msg)
    elif level == "DEBUG":
        logger.debug(msg)
    else:
        logger.info(msg)

# =============== UI ===============
st.set_page_config(page_title="Finder mobiles FR — (Logs)", layout="wide")
st.title("Mobiles FR (06/07) — Google Maps — avec logs détaillés")

with st.sidebar:
    st.subheader("Paramètres")
    # --- Clé API: input masqué, stockée uniquement en session, jamais loguée ---
    api_key_input = st.text_input(
        "Google API Key (Places API)",
        value="",
        type="password",
        help="Collez votre propre clé. Elle n'est pas stockée et ne sera pas loguée."
    )
    if api_key_input:
        st.session_state["API_KEY"] = api_key_input
    api_key = st.session_state.get("API_KEY", "")

    if st.button("Effacer la clé de cette session"):
        st.session_state.pop("API_KEY", None)
        st.experimental_rerun()

    query = st.text_input("Requête (Maps normal)", value="agence immobilière Lyon")
    max_places = st.number_input("Nombre max de lieux à vérifier", min_value=10, max_value=200, value=60, step=10)
    center_lat = st.number_input("Latitude centre", value=45.764043, format="%.6f")
    center_lng = st.number_input("Longitude centre", value=4.835659, format="%.6f")
    radius = st.number_input("Rayon (m)", min_value=1000, max_value=50000, value=15000, step=1000)
    st.caption("⚠️ Chacun utilise sa propre clé. Rien n'est stocké ni logué.")

col_main, col_logs = st.columns((2,1))
run = st.button("Lancer (mobiles FR : 06/07)")

# =============== Net (requests + retry) ===============
def build_session():
    import requests
    from requests.adapters import HTTPAdapter
    from urllib3.util.retry import Retry

    s = requests.Session()
    retry = Retry(
        total=4,
        backoff_factor=0.6,
        status_forcelist=[408, 429, 500, 502, 503, 504],
        allowed_methods=["GET"]
    )
    adapter = HTTPAdapter(max_retries=retry)
    s.mount("http://", adapter)
    s.mount("https://", adapter)
    s.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
    return s

# ===== Mobiles FR : 06/07 (+33 6 / +33 7) =====
REGEX_MOBILE_FR = re.compile(r'(?:\+33[\s\.\-]*[67]|0[67])(?:[\s\.\-]*\d{2}){4}')

def norm_to_mobile_fr(raw: str) -> str | None:
    """Normalise en 06/07 (FR) à partir de 06/07, +336/+337, 336/337."""
    if not raw:
        return None
    s = re.sub(r'[^0-9+]', '', raw)

    # +336XXXXXXXX / +337XXXXXXXX  ->  06XXXXXXXX / 07XXXXXXXX
    if s.startswith('+336') or s.startswith('+337'):
        digits = re.sub(r'\D', '', s[3:])
        return ('0' + digits[:9]) if len(digits) >= 9 else None

    # 336XXXXXXXX / 337XXXXXXXX (sans +)
    if s.startswith('336') or s.startswith('337'):
        digits = re.sub(r'\D', '', s[3:])
        return ('0' + digits[:9]) if len(digits) >= 9 else None

    # 06XXXXXXXXXX / 07XXXXXXXXXX
    if (s.startswith('06') or s.startswith('07')) and len(s) >= 10:
        return s[:10]

    return None

# =============== Google APIs ===============
def places_text_search(sess, api_key: str, query: str, center: tuple[float,float], radius: int, wanted: int):
    """Text Search 'Maps normal' : pas de type imposé → suit la requête telle quelle."""
    url = "https://maps.googleapis.com/maps/api/place/textsearch/json"
    params = {
        "key": api_key, "query": query,
        "location": f"{center[0]},{center[1]}",
        "radius": radius,
        "language": "fr",
    }
    results, page, next_token = [], 0, None
    while True:
        if next_token:
            params["pagetoken"] = next_token
            time.sleep(2.1)  # requis par Google
        try:
            r = sess.get(url, params=params, timeout=25)
            status = r.status_code
            try:
                data = r.json()
            except Exception:
                data = {"_raw": r.text[:4000]}
            api_status = data.get("status")
            err_msg = data.get("error_message")
            ui_log(f"[SEARCH] HTTP {status} | api_status={api_status} | next_token={'YES' if next_token else 'NO'}", "DEBUG")
            if err_msg:
                ui_log(f"[SEARCH] error_message: {err_msg}", "WARN")
            if status != 200:
                ui_log(f"[SEARCH] HTTP status {status}", "WARN")
                break
            batch = data.get("results", []) or []
            results.extend(batch)
            next_token = data.get("next_page_token")
            page += 1
            if not next_token or len(results) >= wanted or page >= 3:
                break
        except Exception as e:
            ui_log(f"[SEARCH][ERR] {type(e).__name__}: {e}", "ERR")
            break
    return results[:wanted]

def place_details(sess, api_key: str, place_id: str):
    url = "https://maps.googleapis.com/maps/api/place/details/json"
    params = {
        "key": api_key, "place_id": place_id,
        "fields": "name,formatted_phone_number,international_phone_number,website,formatted_address",
        "language": "fr",
    }
    try:
        r = sess.get(url, params=params, timeout=25)
        status = r.status_code
        data = r.json()
        api_status = data.get("status")
        err_msg = data.get("error_message")
        if api_status != "OK":
            ui_log(f"[DETAILS] place_id={place_id[:10]}... | HTTP {status} | api_status={api_status} | err={err_msg}", "WARN")
        return data.get("result", {}) or {}
    except Exception as e:
        ui_log(f"[DETAILS][ERR] place_id={place_id[:10]}... | {type(e).__name__}: {e}", "ERR")
        return {}

def scrape_site_for_mobile_fr(sess, url: str) -> str | None:
    from urllib.parse import urlparse
    try:
        netloc = urlparse(url).netloc.lower()
        if any(b in netloc for b in ("facebook.", "instagram.", "linkedin.", "whatsapp.", "linktr.ee", "goo.gl")):
            ui_log(f"[SCRAPE] Ignoré réseau social: {url}", "DEBUG")
            return None
        r = sess.get(url, timeout=15)
        if r.status_code != 200:
            ui_log(f"[SCRAPE] HTTP {r.status_code} {url}", "WARN")
            return None
        m = REGEX_MOBILE_FR.search(r.text)
        if m:
            num = norm_to_mobile_fr(m.group(0))
            if num:
                return num
    except Exception as e:
        ui_log(f"[SCRAPE][ERR] {url} | {type(e).__name__}: {e}", "ERR")
    return None

# =============== RUN ===============
if run:
    with col_logs:
        st.subheader("Logs (live)")
        log_box = st.empty()

    try:
        # --- Blocage si pas de clé ---
        if not api_key:
            st.error("Clé API manquante. Collez votre propre clé Places ici."); st.stop()

        ui_log("[BOOT] Démarrage recherche", "INFO")
        sess = build_session()

        center = (center_lat, center_lng)
        ui_log(f"[SEARCH] query='{query}' | center={center} | radius={radius} | wanted={int(max_places)}", "INFO")

        places = places_text_search(sess, api_key, query, center, int(radius), int(max_places))
        with col_main:
            st.write(f"Résultats Maps bruts: **{len(places)}**")

        rows, seen = [], set()
        progress = col_main.progress(0)

        for i, p in enumerate(places, 1):
            pid = p.get("place_id")
            if not pid:
                ui_log("[WARN] Lieu sans place_id", "WARN")
                continue

            det = place_details(sess, api_key, pid)
            name = (det.get("name") or "").strip()
            website = det.get("website")
            fphone = det.get("formatted_phone_number") or ""
            iphone = det.get("international_phone_number") or ""
            addr = det.get("formatted_address", "")

            found, src = None, ""
            # via API (formatted/international)
            for cand in (iphone, fphone):
                n = norm_to_mobile_fr(cand)
                if n:
                    found = n; src = "Google Maps"
                    ui_log(f"[HIT] {name} | {n} | via API", "INFO")
                    break
            # via site
            if not found and website:
                n = scrape_site_for_mobile_fr(sess, website)
                if n:
                    found = n; src = website
                    ui_log(f"[HIT] {name} | {n} | via site {website}", "INFO")

            if found:
                key = (name.lower(), found)
                if key not in seen:
                    seen.add(key)
                    rows.append({"Agence": name, "Téléphone (06/07)": found, "Adresse": addr, "Source": src})

            if i % 5 == 0:
                ui_log(f"[PROGRESS] vérifiés={i}/{len(places)} | hits={len(rows)}", "DEBUG")

            progress.progress(i/len(places))
            log_box.text("\n".join(st.session_state.ui_logs[-600:]))

            time.sleep(0.10)

        # Affichage résultats
        with col_main:
            if not rows:
                st.warning("Aucun mobile FR (06/07) trouvé.")
            else:
                df = pd.DataFrame(rows).sort_values(by=["Agence"])
                st.dataframe(df, width='stretch')
                csv = df.to_csv(index=False).encode("utf-8")
                st.download_button("Télécharger CSV", data=csv, file_name="mobiles_fr_06_07.csv", mime="text/csv")

        # Récapitulatif
        ui_log(f"[END] vérifiés={len(places)} | hits={len(rows)}", "INFO")
        log_box.text("\n".join(st.session_state.ui_logs[-600:]))

        with col_logs:
            st.caption(f"Logs complets sur disque : `{os.path.abspath(LOG_PATH)}`")

    except Exception as e:
        ui_log(f"[FATAL] {type(e).__name__}: {e}", "ERR")
        with col_logs:
            st.exception(e)
        # dump contexte minimal
        try:
            with open("context_dump.json", "w", encoding="utf-8") as f:
                json.dump({
                    "query": query, "center": [center_lat, center_lng],
                    "radius": radius, "max_places": int(max_places)
                }, f, ensure_ascii=False, indent=2)
            ui_log("[FATAL] Contexte écrit dans context_dump.json", "ERR")
        except Exception as ee:
            ui_log(f"[FATAL] dump contexte KO: {ee}", "ERR")

# Panneau logs live (au repos)
with col_logs:
    st.subheader("Logs (live)")
    st.text("\n".join(st.session_state.ui_logs[-600:]) or "—")
