"""
Genera el dashboard HTML de un cliente a partir de datos reales de Meta Ads.

USO:
    python generar_reporte.py

CONFIGURACION:
    Copia config.example.json a config.json y llena tus datos.
    El token de acceso NUNCA va en config.json -- se lee de la variable
    de entorno META_ACCESS_TOKEN (ver README.md).
"""

import json
import os
import sys
import base64
import re
from datetime import datetime, date, timedelta
from pathlib import Path

import requests
from jinja2 import Template

GRAPH_API_VERSION = "v25.0"
GRAPH_API_BASE = f"https://graph.facebook.com/{GRAPH_API_VERSION}"


MESES_ES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
            "agosto", "septiembre", "octubre", "noviembre", "diciembre"]


def format_range_label(since_d, until_d):
    """Texto legible de un rango de fechas, ej. "2 al 8 de noviembre 2026"
    o, si la semana cruza de mes/año, "27 de octubre al 2 de noviembre 2026"."""
    if since_d.month == until_d.month and since_d.year == until_d.year:
        return f"{since_d.day} al {until_d.day} de {MESES_ES[until_d.month - 1]} {until_d.year}"
    start_txt = f"{since_d.day} de {MESES_ES[since_d.month - 1]}"
    if since_d.year != until_d.year:
        start_txt += f" {since_d.year}"
    return f"{start_txt} al {until_d.day} de {MESES_ES[until_d.month - 1]} {until_d.year}"


# Si cambia la logica de calculo, sube este numero: en la siguiente corrida
# se regeneran UNA vez todas las paginas del historial (el marcador queda en
# docs/archivo/_version.html, que es .html para que el commit automatico lo guarde).
BACKFILL_VERSION = "4-reporte-anual"

TEXTOS = {
    "semana": {
        "report_kind_label": "Reporte semanal",
        "de_periodo": "de la semana",
        "adj_periodo": "semanal",
        "periodo_anterior": "semana anterior",
        "prev_txt": "la semana anterior",
        "resp_txt": "a la semana anterior",
        "this_txt": "esta semana",
        "summary_note": "De lunes a domingo; se actualiza cada lunes con la semana que acaba de terminar.",
    },
    "mes": {
        "report_kind_label": "Reporte mensual",
        "de_periodo": "del mes",
        "adj_periodo": "mensual",
        "periodo_anterior": "mes anterior",
        "prev_txt": "el mes anterior",
        "resp_txt": "al mes anterior",
        "this_txt": "este mes",
        "summary_note": "Mes completo, del primer al último día.",
    },
    "anio": {
        "report_kind_label": "Reporte anual",
        "de_periodo": "del año",
        "adj_periodo": "anual",
        "periodo_anterior": "año anterior",
        "prev_txt": "el mismo periodo del año anterior",
        "resp_txt": "al mismo periodo del año anterior",
        "this_txt": "este año",
        "summary_note": "Suma de enero a diciembre.",
    },
}

# Marca escondida que llevan los reportes anuales de años YA TERMINADOS.
# Si el archivo de un año no la tiene (porque se genero cuando el año iba a
# medias), se vuelve a generar una vez ya cerrado el año.
ANUAL_FINAL_MARK = "<!-- reporte-anual-final -->"


def get_access_token():
    token = os.environ.get("META_ACCESS_TOKEN")
    if not token:
        print("ERROR: no encontre la variable de entorno META_ACCESS_TOKEN.")
        print("Ve el README.md para saber como configurarla.")
        sys.exit(1)
    return token


def fetch_campaign_cost_breakdown(account_id, token, since, until):
    """Calcula el costo real por whatsapp y por formulario, usando SOLO el
    gasto de las campañas que efectivamente generaron cada resultado --
    no el gasto total de la cuenta (que incluye campañas de awareness,
    trafico, etc. que no generan whatsapps ni leads).

    Si una campaña genero AMBOS tipos de resultado (raro, pero posible),
    su gasto se reparte proporcionalmente entre los dos segun cuantos
    resultados de cada tipo produjo.
    """
    url = f"{GRAPH_API_BASE}/{account_id}/insights"
    params = {
        "level": "campaign",
        "fields": "campaign_name,spend,actions",
        "time_range": json.dumps({"since": since, "until": until}),
        "limit": 200,
        "access_token": token,
    }
    resp = requests.get(url, params=params, timeout=30)
    resp.raise_for_status()
    rows = resp.json().get("data", [])

    spend_wa_total = 0.0
    spend_leads_total = 0.0

    for row in rows:
        spend = float(row.get("spend", 0))
        wa_count, lead_count = 0, 0
        for action in row.get("actions", []):
            action_type = action.get("action_type", "")
            if action_type == "onsite_conversion.messaging_conversation_started_7d":
                wa_count = int(float(action.get("value", 0)))
            if action_type == "lead":
                lead_count = int(float(action.get("value", 0)))

        total = wa_count + lead_count
        if total == 0:
            continue  # campaña de awareness/trafico -- no cuenta para ninguno
        spend_wa_total += spend * (wa_count / total)
        spend_leads_total += spend * (lead_count / total)

    return spend_wa_total, spend_leads_total


def fetch_range_insights(account_id, token, since, until):
    """Trae reach, spend, frequency, whatsapp y leads para UN rango de
    fechas exacto (sin desglosar por mes) -- se usa para el resumen de
    "Resumen ejecutivo" cuando el cliente quiere periodos que no son mes
    calendario completo (ej. reportes quincenales)."""
    url = f"{GRAPH_API_BASE}/{account_id}/insights"
    params = {
        "fields": "reach,spend,frequency,actions",
        "time_range": json.dumps({"since": since, "until": until}),
        "access_token": token,
    }
    resp = requests.get(url, params=params, timeout=30)
    resp.raise_for_status()
    data = resp.json().get("data", [])
    if not data:
        return {"reach": 0, "spend": 0.0, "freq": 0.0, "whatsapp": 0, "leads": 0}

    row = data[0]
    wa_count, lead_count = 0, 0
    for action in row.get("actions", []):
        action_type = action.get("action_type", "")
        if action_type == "onsite_conversion.messaging_conversation_started_7d":
            wa_count = int(float(action.get("value", 0)))
        if action_type == "lead":
            lead_count = int(float(action.get("value", 0)))

    return {
        "reach": int(float(row.get("reach", 0))),
        "spend": round(float(row.get("spend", 0)), 2),
        "freq": round(float(row.get("frequency", 0)), 1),
        "whatsapp": wa_count,
        "leads": lead_count,
    }


def classify_objective(name, wa_count, lead_count, reach):
    """Clasifica el objetivo de una campana (o anuncio) por palabras clave
    en su nombre -- reutilizado tanto por el desglose por campana como
    por el top de anuncios por campana."""
    name_lower = name.lower()
    if "reconocimiento" in name_lower or "awareness" in name_lower:
        return "Reconocimiento", reach, True
    if "whatsapp" in name_lower:
        return "Whatsapp", wa_count, False
    if "formulario" in name_lower or "lead" in name_lower:
        return "Formulario", lead_count, False
    # objetivo no identificado por el nombre -- usamos el que mas
    # resultados haya dado como mejor suposicion
    if lead_count > wa_count:
        return "Formulario", lead_count, False
    if wa_count > 0:
        return "Whatsapp", wa_count, False
    return "Otro", reach, True


def fetch_campaigns_breakdown(account_id, token, since, until):
    """Trae reach/spend/whatsapp/leads POR CAMPAÑA (no agregado a nivel
    cuenta) -- para clientes con muchas campañas de objetivos distintos
    donde interesa ver el KPI de cada una por separado, no solo un top 3
    general. Clasifica el objetivo de cada campaña por palabras clave en
    su nombre (whatsapp / formulario / reconocimiento)."""
    url = f"{GRAPH_API_BASE}/{account_id}/insights"
    params = {
        "level": "campaign",
        "fields": "campaign_name,reach,spend,frequency,actions",
        "time_range": json.dumps({"since": since, "until": until}),
        "limit": 200,
        "access_token": token,
    }
    resp = requests.get(url, params=params, timeout=30)
    resp.raise_for_status()
    rows = resp.json().get("data", [])

    campaigns = []
    for row in rows:
        name = row.get("campaign_name", "")
        reach = int(float(row.get("reach", 0)))
        spend = round(float(row.get("spend", 0)), 2)
        freq = round(float(row.get("frequency", 0)), 1)

        wa_count, lead_count = 0, 0
        for action in row.get("actions", []):
            action_type = action.get("action_type", "")
            if action_type == "onsite_conversion.messaging_conversation_started_7d":
                wa_count = int(float(action.get("value", 0)))
            if action_type == "lead":
                lead_count = int(float(action.get("value", 0)))

        objetivo, resultado, es_awareness = classify_objective(name, wa_count, lead_count, reach)
        cost_per_result = (spend / resultado) if (resultado and not es_awareness) else None

        campaigns.append({
            "name": name,
            "objetivo": objetivo,
            "es_awareness": es_awareness,
            "reach": f"{reach:,}",
            "spend": f"${spend:,.2f} MXN",
            "freq": f"{freq:.1f}",
            "resultado": f"{resultado:,}",
            "costo_resultado": f"${cost_per_result:,.2f}" if cost_per_result else "N/A",
            "_spend_raw": spend,
        })

    campaigns.sort(key=lambda c: c["_spend_raw"], reverse=True)
    return campaigns


def fetch_monthly_insights(account_id, token, since, until):
    """Trae reach, spend, clicks, frequency y acciones (whatsapp/leads) por mes."""
    url = f"{GRAPH_API_BASE}/{account_id}/insights"
    params = {
        "fields": "reach,spend,frequency,actions",
        "time_increment": "monthly",
        "time_range": json.dumps({"since": since, "until": until}),
        "access_token": token,
    }
    resp = requests.get(url, params=params, timeout=30)
    resp.raise_for_status()
    data = resp.json().get("data", [])

    months, starts, reach, spend, freq, whatsapp, leads = [], [], [], [], [], [], []
    for row in data:
        start_d = datetime.strptime(row["date_start"], "%Y-%m-%d")
        months.append(MESES_ES[start_d.month - 1][:3].capitalize())
        starts.append(row["date_start"])
        reach.append(int(float(row.get("reach", 0))))
        spend.append(round(float(row.get("spend", 0)), 2))
        freq.append(round(float(row.get("frequency", 0)), 1))

        wa_count, lead_count = 0, 0
        for action in row.get("actions", []):
            action_type = action.get("action_type", "")
            # OJO: Meta reporta el mismo conteo de leads bajo varios nombres
            # distintos (lead, onsite_conversion.lead_grouped,
            # offsite_complete_registration_add_meta_leads, etc). Si sumamos
            # todos los que contienen "lead" se duplica el conteo real.
            # Usamos solo el action_type canonico de cada metrica:
            if action_type == "onsite_conversion.messaging_conversation_started_7d":
                wa_count = int(float(action.get("value", 0)))
            if action_type == "lead":
                lead_count = int(float(action.get("value", 0)))
        whatsapp.append(wa_count)
        leads.append(lead_count)

    return {
        "months": months,
        "starts": starts,
        "reach": reach,
        "spend": spend,
        "freq": freq,
        "whatsapp": whatsapp,
        "leads": leads,
    }


def fetch_video_thumbnail(video_id, token):
    """Los anuncios de video tienen su propio set de miniaturas por
    resolucion (distinto al thumbnail_url generico del creative). Aqui
    pedimos la lista y regresamos la de mayor ancho disponible."""
    url = f"{GRAPH_API_BASE}/{video_id}"
    params = {"fields": "thumbnails", "access_token": token}
    resp = requests.get(url, params=params, timeout=30)
    if not resp.ok:
        return None
    thumbs = resp.json().get("thumbnails", {}).get("data", [])
    if not thumbs:
        return None
    best = max(thumbs, key=lambda t: t.get("width", 0))
    return best.get("uri")


def fetch_boosted_post_media(post_id, token):
    """Cuando el anuncio impulsa una publicacion existente de la pagina
    (en vez de crear un creativo nuevo), ni object_story_spec ni
    asset_feed_spec traen el video/imagen -- hay que pedirselo directo
    al post original."""
    url = f"{GRAPH_API_BASE}/{post_id}"
    params = {
        "fields": "full_picture,attachments{media_type,media,url}",
        "access_token": token,
    }
    resp = requests.get(url, params=params, timeout=30)
    if not resp.ok:
        if os.environ.get("DEBUG_REPORTES"):
            print(f"[DEBUG] fetch_boosted_post_media fallo para post_id={post_id}: {resp.status_code} {resp.text[:200]}")
        return None

    data = resp.json()
    # attachments suele traer mejor resolucion que full_picture cuando existe
    attachments = data.get("attachments", {}).get("data", [])
    for att in attachments:
        media = att.get("media", {})
        image = media.get("image", {})
        if image.get("src"):
            return image["src"]

    if data.get("full_picture"):
        return data["full_picture"]

    return None


def download_and_embed_image(url):
    """Descarga la imagen desde la URL de Meta y la convierte a base64
    incrustada directamente en el HTML.

    IMPORTANTE: los links de imagenes que da la Meta API (scontent-...
    fbcdn.net) tienen una fecha de vencimiento integrada (el parametro
    'oe' en la URL) -- despues de unas semanas, esos links dejan de
    funcionar y la imagen se ve como un cuadro gris/roto. Al descargar la
    imagen UNA VEZ (al momento de generar el reporte) y guardarla como
    base64 dentro del propio HTML, la imagen queda permanente sin
    importar cuanto tiempo pase."""
    if not url or url.startswith("data:"):
        return url  # ya es una imagen manual incrustada, no hay que hacer nada
    try:
        resp = requests.get(url, timeout=20)
        if not resp.ok:
            return url  # si falla, devolvemos la URL original como respaldo
        content_type = resp.headers.get("Content-Type", "image/jpeg").split(";")[0]
        data = base64.b64encode(resp.content).decode("ascii")
        return f"data:{content_type};base64,{data}"
    except requests.RequestException:
        return url  # si falla la descarga, mejor la URL original que nada


def load_manual_image(prefix, index):
    """Si el usuario puso una imagen manual en
    images_manual/{prefix}_{index}.jpg (o .png/.jpeg), la usamos en vez de
    la que trajo la API -- para garantizar buena calidad en anuncios que
    la API no puede traer nitidos. prefix es 'wa' o 'leads' segun el
    ranking (ej. images_manual/wa_1.jpg, images_manual/leads_2.png)."""
    folder = Path(__file__).parent / "images_manual"
    for ext in ("jpg", "jpeg", "png", "webp"):
        candidate = folder / f"{prefix}_{index}.{ext}"
        if candidate.exists():
            mime = "jpeg" if ext == "jpg" else ext
            data = base64.b64encode(candidate.read_bytes()).decode("ascii")
            return f"data:image/{mime};base64,{data}"
    return None


def fetch_ad_level_metrics(account_id, token, date_preset=None, since=None, until=None,
                            attribution_windows=None):
    """Trae reach/spend/whatsapp/leads POR ANUNCIO usando el endpoint
    /insights?level=ad -- el MISMO endpoint y parametros que se usan para
    validar manualmente en el Graph API Explorer. Usamos este en vez de
    anidar insights dentro de /ads porque encontramos que ese segundo
    camino puede dar numeros ligeramente distintos a los que se ven en
    Ads Manager / Explorer."""
    url = f"{GRAPH_API_BASE}/{account_id}/insights"
    params = {
        "level": "ad",
        "fields": "ad_id,ad_name,campaign_id,campaign_name,reach,spend,actions",
        "limit": 200,
        "access_token": token,
    }
    if since and until:
        params["time_range"] = json.dumps({"since": since, "until": until})
    else:
        params["date_preset"] = date_preset or "last_month"
    if attribution_windows:
        params["action_attribution_windows"] = ",".join(attribution_windows)

    rows = []
    next_url, next_params = url, params
    page = 1
    while next_url:
        resp = requests.get(next_url, params=next_params, timeout=30)
        resp.raise_for_status()
        payload = resp.json()
        rows.extend(payload.get("data", []))
        next_url = payload.get("paging", {}).get("next")
        next_params = None
        page += 1
        if page > 20:
            break
    return rows


def fetch_current_campaign_names(token, campaign_ids):
    """Consulta el nombre ACTUAL y real de cada campana directamente a
    Meta (no una suposicion basada en gasto historico). Es la unica forma
    confiable de saber el nombre correcto cuando una campana se renombro
    a medio periodo -- los insights historicos pueden seguir mostrando el
    nombre viejo para los dias anteriores al cambio."""
    if not campaign_ids:
        return {}
    url = f"{GRAPH_API_BASE}/"
    params = {
        "ids": ",".join(str(c) for c in campaign_ids),
        "fields": "name",
        "access_token": token,
    }
    resp = requests.get(url, params=params, timeout=30)
    resp.raise_for_status()
    data = resp.json()
    return {cid: info.get("name", cid) for cid, info in data.items()}


def fetch_top_ad_per_campaign(account_id, token, since=None, until=None,
                               date_preset="last_month", attribution_windows=None,
                               top_n=3):
    """Para clientes con muchas campanas de objetivos distintos, arma el
    top de anuncios POR CAMPAÑA (no un ranking global de toda la cuenta)
    -- asi cada campana (Seminuevos, Formularios, Reconocimiento, etc.)
    muestra su propio mejor anuncio, en vez de que una sola campana con
    mucho presupuesto se lleve todo el ranking general.

    Rankea cada campana por la metrica de SU objetivo (whatsapp si es de
    whatsapp, leads si es de formulario, alcance si es de reconocimiento).
    """
    rows = fetch_ad_level_metrics(
        account_id, token, date_preset=date_preset, since=since, until=until,
        attribution_windows=attribution_windows,
    )

    # Agrupamos por (ID de campaña, nombre de anuncio sin sufijo "-Copia").
    # OJO: usamos el ID de la campaña, NO su nombre, como clave principal
    # -- si renombras una campaña a medio periodo, Meta puede seguir
    # reportando el nombre viejo para parte de los datos historicos,
    # aunque sea la misma campaña. El ID nunca cambia.
    grouped = {}
    campaign_totals = {}  # campaign_id -> {reach, spend, wa, leads, nombres:{nombre: spend}}
    for row in rows:
        campaign_id = row.get("campaign_id") or row.get("campaign_name", "sin_campaña")
        campaign_name = row.get("campaign_name", "Sin campaña")
        ad_name = row.get("ad_name", "")
        reach = int(float(row.get("reach", 0)))
        spend = round(float(row.get("spend", 0)), 2)

        wa_count, lead_count = 0, 0
        for action in row.get("actions", []):
            action_type = action.get("action_type", "")
            if action_type == "onsite_conversion.messaging_conversation_started_7d":
                wa_count = int(float(action.get("value", 0)))
            if action_type == "lead":
                lead_count = int(float(action.get("value", 0)))

        ct = campaign_totals.setdefault(
            campaign_id, {"reach": 0, "spend": 0.0, "whatsapp": 0, "leads": 0, "nombres": {}}
        )
        ct["reach"] += reach
        ct["spend"] += spend
        ct["whatsapp"] += wa_count
        ct["leads"] += lead_count
        # llevamos la cuenta de cuanto gasto acumula cada nombre visto
        # para esta campaña -- el nombre con mas gasto es el "actual"
        # (el viejo, de antes de un renombre, deja de acumular gasto)
        ct["nombres"][campaign_name] = ct["nombres"].get(campaign_name, 0) + spend

        normalized_name = re.sub(
            r"\s*-\s*copia(\s*\d+)?\s*$", "", ad_name, flags=re.IGNORECASE
        ).strip().lower()
        key = (campaign_id, normalized_name or ad_name.strip() or row.get("ad_id"))

        if key not in grouped:
            grouped[key] = {
                "campaign_id": campaign_id,
                "name": ad_name,
                "reach": 0,
                "spend": 0.0,
                "whatsapp": 0,
                "leads": 0,
                "best_ad_id": row.get("ad_id"),
                "best_reach": -1,
            }
        g = grouped[key]
        g["reach"] += reach
        g["spend"] += spend
        g["whatsapp"] += wa_count
        g["leads"] += lead_count
        if reach > g["best_reach"]:
            g["best_reach"] = reach
            g["best_ad_id"] = row.get("ad_id")

    # Para cada campana, clasificamos su objetivo (por su nombre ACTUAL --
    # el que mas gasto acumula) usando el total acumulado de la campana,
    # y escogemos el/los anuncio(s) ganador(es) segun esa metrica.
    # Consultamos el nombre ACTUAL real de cada campaña directamente a
    # Meta -- no adivinamos por gasto historico, porque si la campaña se
    # renombro hace poco, la mayoria del gasto del periodo puede seguir
    # estando bajo el nombre viejo (eso rompia la logica anterior).
    campaign_display_names = fetch_current_campaign_names(token, list(campaign_totals.keys()))

    winners_by_campaign = {}
    for campaign_id, totals in campaign_totals.items():
        current_name = campaign_display_names.get(campaign_id) or max(totals["nombres"], key=totals["nombres"].get)

        objetivo, _, es_awareness = classify_objective(
            current_name, totals["whatsapp"], totals["leads"], totals["reach"]
        )
        metric_key = "reach" if es_awareness else ("whatsapp" if objetivo == "Whatsapp" else "leads")

        ads_in_campaign = [dict(a) for a in grouped.values() if a["campaign_id"] == campaign_id]
        ads_in_campaign.sort(key=lambda a: a[metric_key], reverse=True)
        top = ads_in_campaign[:top_n]
        for ad in top:
            ad["objetivo"] = objetivo
            ad["metric_key"] = metric_key
        winners_by_campaign[campaign_id] = top

    # Pedimos el creativo (thumbnail/texto) solo para los anuncios ganadores
    all_winners = [ad for ads in winners_by_campaign.values() for ad in ads]
    winner_ids = list({a["best_ad_id"] for a in all_winners if a.get("best_ad_id")})
    creative_by_id = fetch_ads_creative_info(account_id, token, winner_ids)

    def enrich(ad, prefix, i):
        info = creative_by_id.get(ad["best_ad_id"], {})
        creative = info.get("creative", {})
        if os.environ.get("DEBUG_REPORTES"):
            print(f"[DEBUG] creative crudo para {ad['name'][:30]!r}: "
                  f"image_url={creative.get('image_url')!r} | "
                  f"thumbnail_url={(creative.get('thumbnail_url') or '')[:80]!r} | "
                  f"object_type={creative.get('object_type')!r} | "
                  f"story_id={creative.get('effective_object_story_id')!r}")
        image = creative.get("image_url") or creative.get("thumbnail_url", "")
        video_id = creative.get("object_story_spec", {}).get("video_data", {}).get("video_id")
        afs = creative.get("asset_feed_spec", {})
        if not video_id and afs.get("videos"):
            video_id = afs["videos"][0].get("video_id")
            if not image:
                image = afs["videos"][0].get("thumbnail_url") or image
        if afs.get("images") and (creative.get("object_type") or "").upper() != "VIDEO":
            image = afs["images"][0].get("url") or image
        story_id = creative.get("effective_object_story_id")

        manual = load_manual_image(prefix, i)
        if manual:
            image = manual
        elif video_id:
            better = fetch_video_thumbnail(video_id, token)
            if better:
                image = better
        elif story_id:
            # Intentamos el post original PRIMERO -- para muchos anuncios
            # modernos (incluso de formato PHOTO), la imagen de mejor
            # calidad vive en la publicacion original, no en el campo
            # clasico "image_url"/"thumbnail_url" del creative, que a
            # veces trae una version mas chica o comprimida.
            better = fetch_boosted_post_media(story_id, token)
            if better:
                image = better

        ad["name"] = (creative.get("body") or ad["name"])[:90]
        ad["format"] = (creative.get("object_type") or "ANUNCIO").upper()
        ad["thumbnail_url"] = download_and_embed_image(image)
        ad["reach"] = f"{ad['reach']:,}"
        ad["spend"] = f"${ad['spend']:,.2f} MXN"
        ad["whatsapp"] = f"{ad['whatsapp']:,}"
        ad["leads"] = f"{ad['leads']:,}"
        return ad

    result_by_theme = {}
    i = 1
    for campaign_id, ads in winners_by_campaign.items():
        campaign_name = campaign_display_names.get(campaign_id, str(campaign_id))
        enriched = [enrich(ad, "campaign", i + idx) for idx, ad in enumerate(ads)]
        for idx, ad in enumerate(enriched):
            ad["_manual_index"] = i + idx
        i += len(ads)
        if not enriched:
            continue
        # Agrupamos por "tema" -- el nombre de la campaña sin la palabra
        # de objetivo (whatsapp/formulario/reconocimiento) -- asi
        # "Hombre Camion Whatsapp" y "Hombre Camion Formulario" quedan
        # juntos bajo "Hombre Camion" en vez de secciones separadas que
        # desperdician espacio horizontal.
        theme = re.sub(
            r"\b(whatsapp|formulario|reconocimiento|awareness|leads?)\b",
            "", campaign_name, flags=re.IGNORECASE,
        )
        theme = re.sub(r"[/\-]+", " ", theme)
        theme = re.sub(r"\s+", " ", theme).strip(" /-")
        theme_key = theme.lower() or campaign_name.lower()
        if theme_key not in result_by_theme:
            result_by_theme[theme_key] = {"campaign_name": theme or campaign_name, "ads": []}
        result_by_theme[theme_key]["ads"].extend(enriched)

    final = list(result_by_theme.values())
    print("  Top por campaña:")
    for group in final:
        for ad in group["ads"]:
            idx = ad.get("_manual_index", "?")
            print(f"    [{group['campaign_name']}] campaign_{idx} | {ad['format']} | {ad['name'][:40]}")
    return final


def fetch_ads_creative_info(account_id, token, ad_ids):
    """Trae SOLO la info de creativo (thumbnail, texto, formato) para una
    lista puntual de ad_ids -- se usa solo para los pocos anuncios que
    ganaron el ranking, no para toda la cuenta."""
    if not ad_ids:
        return {}
    url = f"{GRAPH_API_BASE}/"
    params = {
        "ids": ",".join(ad_ids),
        "fields": (
            "name,creative{id,thumbnail_url.width(1080).height(1350),body,"
            "object_type,image_url,object_story_spec,effective_object_story_id,"
            "asset_feed_spec{images{url},videos{video_id,thumbnail_url}}}"
        ),
        "access_token": token,
    }
    resp = requests.get(url, params=params, timeout=30)
    resp.raise_for_status()
    return resp.json()


def fetch_top_ads(account_id, token, date_preset="last_month", since=None, until=None,
                   limit=3, attribution_windows=None):
    """Trae los anuncios y arma DOS rankings separados: top por whatsapps
    generados y top por formularios generados (nunca se combinan, porque
    suelen ser objetivos de campanas distintas).

    Antes de rankear, agrupa por el NOMBRE del anuncio (sin sufijo
    "- Copia N") -- es comun que el MISMO anuncio corra duplicado en
    varias campanas (ej. una por ciudad), y si no se agrupan, cada copia
    cuenta por separado y se subestima el rendimiento real del anuncio.

    Se puede filtrar por date_preset (ej. "last_month") O por un rango
    personalizado pasando since/until (ej. para reportes quincenales).

    attribution_windows: lista opcional como ["7d_click","1d_view"] para
    forzar la misma ventana de atribucion que usa Ads Manager, si los
    numeros no cuadran contra la UI (ver README para como diagnosticarlo).
    """
    rows = fetch_ad_level_metrics(
        account_id, token, date_preset=date_preset, since=since, until=until,
        attribution_windows=attribution_windows,
    )

    grouped = {}  # key = nombre normalizado -> datos acumulados
    for row in rows:
        reach = int(float(row.get("reach", 0)))
        spend = round(float(row.get("spend", 0)), 2)
        ad_name = row.get("ad_name", "")
        ad_id = row.get("ad_id")

        wa_count, lead_count = 0, 0
        for action in row.get("actions", []):
            action_type = action.get("action_type", "")
            if action_type == "onsite_conversion.messaging_conversation_started_7d":
                wa_count = int(float(action.get("value", 0)))
            if action_type == "lead":
                lead_count = int(float(action.get("value", 0)))

        # OJO: agrupamos por el nombre del anuncio SIN el sufijo
        # "- Copia N" -- es la convencion que usa esta cuenta para
        # duplicar el mismo anuncio en varias campanas (ej. una por
        # ciudad). Ni el texto del creativo ni su ID son confiables para
        # esto (dos anuncios distintos pueden compartir texto casi
        # identico, y el ID del creativo cambia en cada copia).
        normalized_name = re.sub(
            r"\s*-\s*copia(\s*\d+)?\s*$", "", ad_name, flags=re.IGNORECASE
        ).strip().lower()
        key = normalized_name or ad_name.strip() or ad_id

        if key not in grouped:
            grouped[key] = {
                "name": ad_name,
                "reach": 0,
                "spend": 0.0,
                "whatsapp": 0,
                "leads": 0,
                "best_ad_id": ad_id,   # ad_id representativo, para pedir su creativo despues
                "best_reach": -1,
                "n_campañas": 0,
                "_rows": [],
            }
        g = grouped[key]
        g["reach"] += reach
        g["spend"] += spend
        g["whatsapp"] += wa_count
        g["leads"] += lead_count
        g["n_campañas"] += 1
        g["_rows"].append((ad_id, ad_name, wa_count, lead_count))
        if reach > g["best_reach"]:
            g["best_reach"] = reach
            g["best_ad_id"] = ad_id

    all_ads = list(grouped.values())

    if os.environ.get("DEBUG_REPORTES"):
        for a in all_ads:
            if a["whatsapp"] > 0 or a["leads"] > 0:
                print(f"[DEBUG] grupo {a['name'][:40]!r} -> wa={a['whatsapp']} leads={a['leads']} filas={a['n_campañas']}")
                for row in a["_rows"]:
                    print(f"         ad_id={row[0]} ad_name={row[1]!r} wa={row[2]} leads={row[3]}")

    # OJO: si un mismo anuncio aparece en los dos rankings (genero tanto
    # whatsapps como leads), NO podemos usar el mismo dict para ambos --
    # al formatear los numeros como texto en un ranking, se corrompe la
    # comparacion numerica del otro. Por eso sacamos copias independientes.
    candidatos_wa = sorted(
        [dict(a) for a in all_ads if a["whatsapp"] > 0],
        key=lambda a: a["whatsapp"], reverse=True,
    )[:limit]
    candidatos_leads = sorted(
        [dict(a) for a in all_ads if a["leads"] > 0],
        key=lambda a: a["leads"], reverse=True,
    )[:limit]

    # Pedimos la info de creativo SOLO para los ganadores de ambos
    # rankings (unos pocos anuncios, no toda la cuenta).
    winner_ids = list({a["best_ad_id"] for a in (candidatos_wa + candidatos_leads) if a["best_ad_id"]})
    creative_by_id = fetch_ads_creative_info(account_id, token, winner_ids)

    def enrich_with_creative(ad, prefix, i):
        info = creative_by_id.get(ad["best_ad_id"], {})
        creative = info.get("creative", {})
        image = creative.get("image_url") or creative.get("thumbnail_url", "")
        video_id = creative.get("object_story_spec", {}).get("video_data", {}).get("video_id")
        afs = creative.get("asset_feed_spec", {})
        if not video_id and afs.get("videos"):
            video_id = afs["videos"][0].get("video_id")
            if not image:
                image = afs["videos"][0].get("thumbnail_url") or image
        if afs.get("images") and (creative.get("object_type") or "").upper() != "VIDEO":
            image = afs["images"][0].get("url") or image
        story_id = creative.get("effective_object_story_id")

        manual = load_manual_image(prefix, i)
        if manual:
            image = manual
        elif video_id:
            better = fetch_video_thumbnail(video_id, token)
            if better:
                image = better
        elif story_id:
            better = fetch_boosted_post_media(story_id, token)
            if better:
                image = better

        ad["name"] = (creative.get("body") or ad["name"])[:90]
        ad["format"] = (creative.get("object_type") or "ANUNCIO").upper()
        ad["thumbnail_url"] = download_and_embed_image(image)
        ad["reach"] = f"{ad['reach']:,}"
        ad["spend"] = f"${ad['spend']:,.2f} MXN"
        ad["whatsapp"] = f"{ad['whatsapp']:,}"
        ad["leads"] = f"{ad['leads']:,}"
        return ad

    top_whatsapp = [enrich_with_creative(ad, "wa", i) for i, ad in enumerate(candidatos_wa, start=1)]
    top_leads = [enrich_with_creative(ad, "leads", i) for i, ad in enumerate(candidatos_leads, start=1)]

    print("  Top Whatsapps:", ", ".join(f"{a['name'][:30]} ({a['whatsapp']})" for a in top_whatsapp) or "(ninguno)")
    print("  Top Formularios:", ", ".join(f"{a['name'][:30]} ({a['leads']})" for a in top_leads) or "(ninguno)")

    return {"whatsapp": top_whatsapp, "leads": top_leads}


def build_insights(current, previous, top_ads=None, kind="semana"):
    """Genera lecturas automaticas comparando el periodo actual contra el
    periodo anterior COMPARABLE (mismo numero de dias) -- funciona igual
    de bien para reportes mensuales que para quincenales, porque recibe
    los datos ya resueltos para el periodo correcto (no asume "mes")."""
    t = TEXTOS[kind]
    insights = []
    r_prev, r_cur = previous["reach"], current["reach"]
    s_prev, s_cur = previous["spend"], current["spend"]
    leads_prev = previous["whatsapp"] + previous["leads"]
    leads_cur = current["whatsapp"] + current["leads"]

    if r_prev:
        pct = round((r_cur - r_prev) / r_prev * 100, 1)
        direction = "subió" if pct >= 0 else "cayó"
        insights.append(f"El alcance {direction} {abs(pct)}% respecto {t['resp_txt']} ({r_prev:,} → {r_cur:,}).")
    elif r_cur:
        insights.append(f"Se alcanzaron {r_cur:,} personas {t['this_txt']} (no hay {t['periodo_anterior']} para comparar).")

    if leads_prev:
        pct = round((leads_cur - leads_prev) / leads_prev * 100, 1)
        direction = "aumentaron" if pct >= 0 else "cayeron"
        insights.append(f"Los resultados totales (whatsapp + formularios) {direction} {abs(pct)}% respecto {t['resp_txt']} ({leads_prev} → {leads_cur}).")
    elif leads_cur:
        insights.append(f"Se generaron {leads_cur} resultados totales (whatsapp + formularios) {t['this_txt']}.")

    if leads_cur and s_cur:
        cpl_cur = s_cur / leads_cur
        line = f"El costo promedio por resultado (whatsapp o formulario) fue de ${cpl_cur:,.2f} MXN"
        if leads_prev and s_prev:
            cpl_prev = s_prev / leads_prev
            pct = round((cpl_cur - cpl_prev) / cpl_prev * 100, 1)
            direction = "más caro" if pct >= 0 else "más barato"
            line += f", {abs(pct)}% {direction} que {t['prev_txt']} (${cpl_prev:,.2f} MXN)."
        else:
            line += "."
        insights.append(line)

    if leads_cur:
        pct_wa = round(current["whatsapp"] / leads_cur * 100)
        pct_leads = 100 - pct_wa
        canal = "Whatsapp" if pct_wa >= pct_leads else "los formularios"
        insights.append(f"{pct_wa}% de los resultados vinieron de Whatsapp y {pct_leads}% de formularios -- el canal dominante {t['this_txt']} fue {canal}.")

    if top_ads:
        wa_winner = top_ads.get("whatsapp") or []
        leads_winner = top_ads.get("leads") or []
        if wa_winner:
            insights.append(f'El anuncio con más conversaciones de Whatsapp fue "{wa_winner[0]["name"][:60]}" ({wa_winner[0]["whatsapp"]} conversaciones).')
        if leads_winner:
            insights.append(f'El anuncio con más formularios fue "{leads_winner[0]["name"][:60]}" ({leads_winner[0]["leads"]} formularios).')

    return insights or [f"Sin cambios significativos respecto {t['resp_txt']}."]


def weekly_filename(start_d, end_d):
    """Nombre de un reporte semanal, ej. 2026-11-30_a_2026-12-06.html"""
    return f"{start_d:%Y-%m-%d}_a_{end_d:%Y-%m-%d}.html"


def build_archive_index(archive_dir, client_name, agency_name, main_filename):
    """Pagina del historial con dos secciones:
    - Reportes semanales: solo las semanas del mes en curso.
    - Reportes mensuales: todos los meses ya terminados.
    El tipo se reconoce por el NOMBRE del archivo (las semanas llevan "_a_"),
    porque una semana puede caer completa dentro de un solo mes."""
    archivos = sorted(archive_dir.glob("*.html"), reverse=True)
    archivos = [f for f in archivos if f.name != "index.html" and not f.name.startswith("_")]

    semanales, mensuales, anuales = [], [], []
    for f in archivos:
        slug = f.stem
        try:
            if slug.startswith("anual-"):   # "anual-2026"
                year = slug.split("-")[1]
                en_curso = "" if ANUAL_FINAL_MARK in f.read_text(encoding="utf-8") else " (en curso)"
                anuales.append(f'<li><a href="{f.name}">Reporte anual {year}{en_curso}</a></li>')
            elif "_a_" in slug:      # "2026-11-30_a_2026-12-06"
                a, b = slug.split("_a_")
                start_d = datetime.strptime(a, "%Y-%m-%d").date()
                end_d = datetime.strptime(b, "%Y-%m-%d").date()
                semanales.append(f'<li><a href="{f.name}">Semana del {format_range_label(start_d, end_d)}</a></li>')
            else:                  # "2026-11"
                year, month = slug.split("-")
                mensuales.append(f'<li><a href="{f.name}">{MESES_ES[int(month) - 1].capitalize()} {year}</a></li>')
        except (ValueError, IndexError):
            mensuales.append(f'<li><a href="{f.name}">{slug}</a></li>')

    html = f"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Historial de reportes — {client_name}</title>
<style>
  body{{font-family:Calibri,Arial,sans-serif;background:#FAFAF8;color:#1B2A3B;max-width:600px;margin:60px auto;padding:0 20px;}}
  h1{{font-size:22px;}}
  h2{{font-size:16px;color:#63707D;margin-top:34px;}}
  ul{{list-style:none;padding:0;}}
  li{{margin-bottom:10px;}}
  a{{color:#E15241;font-size:16px;text-decoration:none;}}
  a:hover{{text-decoration:underline;}}
  .back{{margin-top:30px;display:inline-block;font-size:13px;color:#63707D;}}
</style>
</head>
<body>
  <h1>Historial de reportes — {client_name}</h1>
  {('<h2>Reporte anual</h2><ul>' + "".join(anuales) + '</ul>') if anuales else ""}
  <h2>Reportes semanales (mes en curso)</h2>
  <ul>
    {"".join(semanales) if semanales else "<li>Aun no hay semanas completas este mes.</li>"}
  </ul>
  <h2>Reportes mensuales</h2>
  <ul>
    {"".join(mensuales) if mensuales else "<li>Aun no hay reportes mensuales.</li>"}
  </ul>
  <a class="back" href="../{main_filename}">← Volver al reporte mas reciente</a>
</body>
</html>"""
    (archive_dir / "index.html").write_text(html, encoding="utf-8")


def build_monthly_table(config, token, monthly, year, end_d):
    """Tabla mes a mes del reporte anual (enero -> ultimo mes con datos).
    El costo x whatsapp / x formulario de cada mes se calcula con el gasto
    de las campañas de cada objetivo, igual que en el resumen."""
    rows = []
    for i, st in enumerate(monthly["starts"]):
        m_start = datetime.strptime(st, "%Y-%m-%d").date()
        if m_start.year != year or m_start > end_d:
            continue
        if not monthly["spend"][i] and not monthly["reach"][i]:
            continue  # mes sin pauta
        m_end = min(month_end(m_start), end_d)
        wa, ld = monthly["whatsapp"][i], monthly["leads"][i]
        s_wa, s_ld = fetch_campaign_cost_breakdown(
            config["account_id"], token, st, m_end.strftime("%Y-%m-%d"))
        rows.append({
            "mes": MESES_ES[m_start.month - 1].capitalize() + (" (en curso)" if m_end < month_end(m_start) else ""),
            "reach": f"{monthly['reach'][i]:,}",
            "spend": f"${monthly['spend'][i]:,.2f}",
            "whatsapp": f"{wa:,}",
            "leads": f"{ld:,}",
            "cost_wa": f"${s_wa / wa:,.2f}" if wa else "N/A",
            "cost_lead": f"${s_ld / ld:,.2f}" if ld else "N/A",
            "freq": f"{monthly['freq'][i]:.1f}",
            "_results": wa + ld,
            "_spend": monthly["spend"][i],
        })
    return rows


def build_period_report(config, token, template, monthly, kind, start_d, end_d, archive_url,
                        annual_url=None):
    """Arma el HTML de UN periodo (una semana o un mes completo).
    Regresa None si en ese periodo no hubo actividad (asi no se generan
    paginas vacias de meses en que el cliente no se anunciaba)."""
    account_id = config["account_id"]
    t = TEXTOS[kind]
    since = start_d.strftime("%Y-%m-%d")
    until = end_d.strftime("%Y-%m-%d")
    if kind == "semana":
        kpi_period_label = f"de la semana del {format_range_label(start_d, end_d)}"
        prev_end = start_d - timedelta(days=1)
        prev_start = prev_end - timedelta(days=6)
    elif kind == "mes":
        kpi_period_label = f"del mes de {MESES_ES[start_d.month - 1]} {start_d.year}"
        prev_end = start_d - timedelta(days=1)          # ultimo dia del mes anterior
        prev_start = prev_end.replace(day=1)
    else:  # "anio": del 1 de enero al cierre (31 dic, o el domingo pasado si el año va a medias)
        year_closed = end_d.month == 12 and end_d.day == 31
        if year_closed:
            kpi_period_label = f"del año {start_d.year}"
        else:
            kpi_period_label = (f"del año {start_d.year} "
                                f"(acumulado del {format_range_label(start_d, end_d)})")
        # Se compara contra el MISMO rango del año anterior (ej. 1 ene - 20 dic)
        prev_start = start_d.replace(year=start_d.year - 1)
        prev_end = end_d.replace(year=end_d.year - 1, day=min(end_d.day, 28)) if (end_d.month == 2 and end_d.day == 29) else end_d.replace(year=end_d.year - 1)

    print(f"  Periodo ({kind}): {since} a {until}")
    cur = fetch_range_insights(account_id, token, since, until)
    if kind in ("mes", "anio") and not cur["spend"] and not cur["reach"]:
        print("    Sin actividad en este periodo -- no se genera pagina.")
        return None

    top_ads = None
    if not config.get("top_ads_per_campaign"):
        top_ads = fetch_top_ads(
            account_id, token, since=since, until=until,
            attribution_windows=config.get("attribution_windows"),
        )

    # Costo por whatsapp/formulario con el gasto REAL de las campañas de
    # cada objetivo (no con el gasto total de la cuenta).
    spend_wa, spend_leads = fetch_campaign_cost_breakdown(account_id, token, since, until)
    cost_per_wa = (spend_wa / cur["whatsapp"]) if cur["whatsapp"] else 0
    cost_per_lead = (spend_leads / cur["leads"]) if cur["leads"] else 0

    previous = fetch_range_insights(
        account_id, token, prev_start.strftime("%Y-%m-%d"), prev_end.strftime("%Y-%m-%d")
    )
    insights = build_insights(cur, previous, top_ads=top_ads, kind=kind)

    monthly_table = None
    summary_note = t["summary_note"]
    if kind == "anio":
        monthly_table = build_monthly_table(config, token, monthly, start_d.year, end_d)
        if monthly_table:
            best_res = max(monthly_table, key=lambda r: r["_results"])
            if best_res["_results"]:
                insights.insert(0, f"El mes con más resultados fue {best_res['mes'].split(' (')[0].lower()} "
                                   f"({best_res['_results']:,} entre whatsapps y formularios).")
            con_res = [r for r in monthly_table if r["_results"]]
            if len(con_res) > 1:
                cheap = min(con_res, key=lambda r: r["_spend"] / r["_results"])
                insights.insert(1, f"El mes con el costo por resultado más bajo fue {cheap['mes'].split(' (')[0].lower()} "
                                   f"(${cheap['_spend'] / cheap['_results']:,.2f} MXN por whatsapp o formulario).")
            primero = monthly_table[0]["mes"].split(" (")[0].lower()
            if primero != "enero":
                summary_note = f"La pauta del año empezó en {primero}."
        if not year_closed:
            summary_note += " El año sigue en curso: se actualiza cada lunes hasta cerrar diciembre."

    campaigns_breakdown = None
    if config.get("show_campaign_breakdown"):
        campaigns_breakdown = fetch_campaigns_breakdown(account_id, token, since, until)

    top_ads_by_campaign = None
    if config.get("top_ads_per_campaign"):
        top_ads_by_campaign = fetch_top_ad_per_campaign(
            account_id, token, since=since, until=until,
            attribution_windows=config.get("attribution_windows"),
            top_n=config.get("top_ads_per_campaign_count", 3),
        )

    # Las graficas son mensuales: cada pagina muestra los meses hasta el
    # final de SU periodo (la pagina principal llega hasta el mes en curso).
    keep = [i for i, st in enumerate(monthly["starts"]) if st <= until
            and (kind != "anio" or st.startswith(str(start_d.year)))]
    pick = lambda key: json.dumps([monthly[key][i] for i in keep])

    t = dict(t, summary_note=summary_note)
    html = template.render(
        agency_name=config.get("agency_name", "Quattro Marketing"),
        client_name=config["client_name"],
        period_label=str(start_d.year) if kind == "anio" else config.get("period_label", str(end_d.year)),
        monthly_table=monthly_table,
        annual_url=annual_url,
        annual_year=end_d.year,
        kpi_period_label=kpi_period_label,
        kpi_reach=f"{cur['reach']:,}",
        kpi_spend=f"${cur['spend']:,.2f} MXN",
        kpi_whatsapp=f"{cur['whatsapp']:,}",
        kpi_leads=f"{cur['leads']:,}",
        kpi_frequency=f"{cur['freq']:.1f}",
        kpi_cost_per_wa=f"${cost_per_wa:,.2f}" if cur["whatsapp"] else "N/A",
        kpi_cost_per_lead=f"${cost_per_lead:,.2f}" if cur["leads"] else "N/A",
        alert_tag=None,
        alert_text=None,
        top_ads_whatsapp=(top_ads["whatsapp"] if top_ads else []),
        top_ads_leads=(top_ads["leads"] if top_ads else []),
        top_ads_by_campaign=top_ads_by_campaign,
        campaigns_breakdown=campaigns_breakdown,
        insights=insights,
        archive_url=archive_url,
        months_json=pick("months"),
        reach_json=pick("reach"),
        whatsapp_json=pick("whatsapp"),
        leads_json=pick("leads"),
        generated_date=date.today().strftime("%d/%m/%Y"),
        **t,
    )
    if kind == "anio" and year_closed:
        html += "\n" + ANUAL_FINAL_MARK + "\n"
    return html


def month_end(d):
    nxt = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
    return nxt - timedelta(days=1)


def parse_month(txt):
    """Acepta "2026-01" o "2026-01-01" y regresa el dia 1 de ese mes."""
    txt = str(txt).strip()
    fmt = "%Y-%m" if len(txt) == 7 else "%Y-%m-%d"
    return datetime.strptime(txt, fmt).date().replace(day=1)


def main():
    config_path = Path(__file__).parent / "config.json"
    if not config_path.exists():
        print("ERROR: no encontre config.json. Copia config.example.json y llenalo.")
        sys.exit(1)
    config = json.loads(config_path.read_text(encoding="utf-8"))

    token = get_access_token()
    account_id = config["account_id"]
    since = config["since"]   # ej. "2026-01-01"
    until = config["until"]   # "today" para usar la fecha de hoy
    if str(until).strip().lower() == "today":
        until = date.today().strftime("%Y-%m-%d")
    today_d = datetime.strptime(until, "%Y-%m-%d").date()
    current_month = today_d.replace(day=1)
    backfill_from = parse_month(config.get("backfill_from", since))

    print(f"Jalando datos de {account_id}...")
    monthly = fetch_monthly_insights(account_id, token, since, until)
    template = Template((Path(__file__).parent / "template.html").read_text(encoding="utf-8"))

    output_dir = Path(__file__).parent / config.get("output_dir", "output")
    output_dir.mkdir(exist_ok=True, parents=True)
    main_filename = config.get("output_filename", "dashboard.html")
    # Historial ENCENDIDO por defecto (aunque config.json no traiga "archive_url").
    # Para apagarlo: "enable_history": false en config.json.
    archive_url = (config.get("archive_url") or "archivo/index.html") if config.get("enable_history", True) else None

    # Ultima semana completa (lunes a domingo). Una semana pertenece al mes
    # de su DOMINGO: la del 30 de nov al 6 de dic cuenta como de diciembre.
    week_end = today_d - timedelta(days=today_d.weekday() + 1)
    week_start = week_end - timedelta(days=6)

    # 1) PAGINA PRINCIPAL
    #    - Si la ultima semana completa es del mes en curso -> reporte SEMANAL.
    #    - Si no (ej. lunes 1 de mes) -> reporte MENSUAL del mes que acaba de terminar.
    # El link al reporte anual apunta al año de la semana que se reporta.
    annual_year = week_end.year
    main_annual = f"archivo/anual-{annual_year}.html" if archive_url else None
    if week_end.month == today_d.month and week_end.year == today_d.year:
        html = build_period_report(config, token, template, monthly, "semana",
                                   week_start, week_end, archive_url, main_annual)
    else:
        prev_m = (current_month - timedelta(days=1)).replace(day=1)
        html = build_period_report(config, token, template, monthly, "mes",
                                   prev_m, month_end(prev_m), archive_url, main_annual)
        if html is None:  # mes sin actividad: mostramos la semana igual
            html = build_period_report(config, token, template, monthly, "semana",
                                       week_start, week_end, archive_url, main_annual)
    output_file = output_dir / main_filename
    output_file.write_text(html, encoding="utf-8")
    print(f"Dashboard principal generado en: {output_file}")

    if not archive_url:
        return

    # 2) HISTORIAL. Las copias viven en docs/archivo/, una carpeta mas
    #    adentro, por eso su link al historial es "index.html".
    archive_dir = output_dir / "archivo"
    archive_dir.mkdir(exist_ok=True, parents=True)
    marker = archive_dir / "_version.html"
    regenerate_all = not marker.exists() or marker.read_text(encoding="utf-8").strip() != BACKFILL_VERSION
    if regenerate_all:
        print(f"Cambio la logica (version {BACKFILL_VERSION}): se regenera todo el historial una vez.")

    # 2a) MENSUALES: todos los meses ya terminados desde backfill_from.
    #     Cuando termina un mes, su reporte mensual se crea solo (no existe aun).
    m = backfill_from
    while m < current_month:
        out = archive_dir / f"{m:%Y-%m}.html"
        if regenerate_all or not out.exists():
            html_mes = build_period_report(config, token, template, monthly, "mes",
                                           m, month_end(m), "index.html")
            if html_mes:
                out.write_text(html_mes, encoding="utf-8")
            elif out.exists():
                out.unlink()  # mes sin actividad: sin pagina vacia
        m = month_end(m) + timedelta(days=1)

    # 2b) SEMANALES: solo las semanas completas del mes en curso.
    semanas_vigentes = set()
    w_end = week_end
    while w_end.month == today_d.month and w_end.year == today_d.year:
        w_start = w_end - timedelta(days=6)
        name = weekly_filename(w_start, w_end)
        semanas_vigentes.add(name)
        out = archive_dir / name
        if w_end == week_end:
            out.write_text(html.replace(f'href="{archive_url}"', 'href="index.html"')
                               .replace(f'href="{main_annual}"', f'href="anual-{annual_year}.html"'),
                           encoding="utf-8")
        elif regenerate_all or not out.exists():
            out.write_text(build_period_report(config, token, template, monthly, "semana",
                                               w_start, w_end, "index.html"), encoding="utf-8")
        w_end -= timedelta(days=7)

    # 2c) Las semanas de meses que ya terminaron desaparecen: ese mes ya
    #     tiene su reporte mensual. (Incluye el formato viejo AAAA-MM-DD.html.)
    for f in archive_dir.glob("*.html"):
        es_semanal = not f.stem.startswith("anual-") and ("_a_" in f.stem or len(f.stem) == 10)
        if es_semanal and f.name not in semanas_vigentes:
            print(f"  Se quita la semana {f.name} (su mes ya tiene reporte mensual)")
            f.unlink()

    # 2d) REPORTES ANUALES (enero a diciembre), uno por año:
    #     - año en curso: acumulado al domingo pasado, se actualiza cada lunes.
    #     - años cerrados: se generan una vez ya completos y no se tocan mas.
    for year in range(backfill_from.year, annual_year + 1):
        y_start = date(year, 1, 1)
        y_end = min(date(year, 12, 31), week_end)
        if y_end < y_start:
            continue
        out = archive_dir / f"anual-{year}.html"
        closed = y_end == date(year, 12, 31)
        ya_final = out.exists() and ANUAL_FINAL_MARK in out.read_text(encoding="utf-8")
        if closed and ya_final and not regenerate_all:
            continue
        html_anual = build_period_report(config, token, template, monthly, "anio",
                                         y_start, y_end, "index.html")
        if html_anual:
            out.write_text(html_anual, encoding="utf-8")

    marker.write_text(BACKFILL_VERSION, encoding="utf-8")
    build_archive_index(archive_dir, config["client_name"], config.get("agency_name", ""), main_filename)
    print("Historial actualizado.")


if __name__ == "__main__":
    main()
