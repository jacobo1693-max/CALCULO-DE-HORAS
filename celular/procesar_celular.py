# -*- coding: utf-8 -*-
"""
procesar_celular.py
--------------------
Recibe las checadas que los trabajadores mandan desde el celular (página checar.html),
las revisa y las convierte en checadas normales para tu app de Control de Asistencia.

Qué hace cada minuto:
  1. Lee las checadas pendientes de la colección 'bm160sync_mobile'.
  2. Usa la hora del SERVIDOR de Firebase (no la del celular), para que nadie pueda
     cambiar la hora de su teléfono.
  3. Revisa que el número de empleado exista y que la ubicación esté dentro de una zona
     permitida (las zonas se dan de alta en la app: Configuración > Checar desde el celular).
  4. Si todo está bien: crea la checada en 'bm160sync_punches' (la app la ve al sincronizar)
     y guarda la selfie en 'bm160sync_fotos'.
  5. Si algo está mal: la manda a 'bm160sync_rechazadas' con el motivo.
  6. Borra la solicitud pendiente.

Además, cada 30 minutos publica la lista de números de empleado (con su primer nombre)
en 'bm160sync_public/empleados', para que la página del celular pueda saludar y avisar
si alguien escribe mal su número.

Usa el MISMO archivo firebase-credenciales.json que sync_checador.py (ponlo en la misma
carpeta). Déjalo corriendo en una computadora que esté prendida en horario de trabajo.

    python procesar_celular.py
"""

import json
import time
import math
import base64
import hashlib
from datetime import datetime, timezone, timedelta

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding
from cryptography.hazmat.primitives.serialization import load_der_public_key
import firebase_admin
from firebase_admin import credentials, firestore

SERVICE_ACCOUNT_FILE = "firebase-credenciales.json"
INTERVALO_SEGUNDOS = 60
REFRESCAR_EMPLEADOS_MIN = 30
REFRESCAR_ZONAS_MIN = 10
SEGUNDOS_MIN_ENTRE_CHECADAS = 60   # evita duplicados de la misma persona


def log(msg):
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def conectar():
    if not firebase_admin._apps:
        firebase_admin.initialize_app(credentials.Certificate(SERVICE_ACCOUNT_FILE))
    return firestore.client()


def distancia_m(lat1, lon1, lat2, lon2):
    R = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R * math.asin(math.sqrt(a))


def _b64u(t):
    t = str(t)
    return base64.urlsafe_b64decode(t + "=" * (-len(t) % 4))


def verificar_bio(bio, d, usados):
    """Verifica la firma WebAuthn (huella/rostro del celular). Devuelve None si está bien, o el motivo."""
    try:
        if d.get("cid") != bio.get("cid"):
            return "Huella/rostro de otro celular (no coincide con el registrado)"
        ad, cdj, sig = _b64u(d["ad"]), _b64u(d["cdj"]), _b64u(d["sig"])
        if hashlib.sha256(str(bio.get("rp", "")).encode()).digest() != ad[:32]:
            return "Firma de huella inválida (dominio distinto)"
        flags = ad[32]
        if not (flags & 0x01 and flags & 0x04):
            return "No se verificó la huella o rostro"
        c = json.loads(cdj.decode("utf-8"))
        if c.get("type") != "webauthn.get":
            return "Firma de huella inválida (tipo)"
        ch = c.get("challenge")
        if not ch or ch in usados:
            return "Firma de huella repetida"
        signed = ad + hashlib.sha256(cdj).digest()
        key = load_der_public_key(_b64u(bio["pub"]))
        alg = int(bio.get("alg", -7))
        if alg == -7:
            key.verify(sig, signed, ec.ECDSA(hashes.SHA256()))
        elif alg == -257:
            key.verify(sig, signed, padding.PKCS1v15(), hashes.SHA256())
        else:
            return "Algoritmo de huella no soportado"
        usados.add(ch)
        return None
    except Exception:
        return "Firma de huella inválida"


def procesar_registros(db, empleados):
    """Registros de huella/rostro nuevos: quedan PENDIENTES hasta que el administrador los apruebe en la app."""
    regs = list(db.collection("bm160sync_bioreg").stream())
    for doc in regs:
        d = doc.to_dict() or {}
        id_ = str(d.get("id", "")).strip()
        motivo = None
        if not id_ or not d.get("cid") or not d.get("pub"):
            motivo = "Registro de huella incompleto"
        elif empleados and id_ not in empleados:
            motivo = "Registro de huella: número de empleado no existe"
        elif empleados and empleados[id_].get("activo") is False:
            motivo = "Registro de huella: empleado dado de baja"
        else:
            ya = db.collection("bm160sync_biometria").document(id_).get()
            if ya.exists and (ya.to_dict() or {}).get("estado") == "aprobada":
                motivo = "Registro de huella: ya tiene una aprobada (quítala en la app para registrar otra)"
        if motivo is None:
            db.collection("bm160sync_biometria").document(id_).set({
                "id": id_, "cid": d["cid"], "pub": d["pub"], "alg": d.get("alg", -7), "rp": d.get("rp", ""),
                "foto": d.get("foto", ""), "dev": d.get("dev", ""), "mod": d.get("mod", ""), "estado": "pendiente", "creado": d.get("creado"),
            })
            db.collection("bm160sync_public").document("bio").set({"pend": firestore.ArrayUnion([id_])}, merge=True)
            log(f"REGISTRO DE HUELLA pendiente de aprobar: {id_}")
        else:
            db.collection("bm160sync_rechazadas").add({"id": id_, "motivo": motivo, "creado": d.get("creado"), "revisado": firestore.SERVER_TIMESTAMP})
            log(f"RECHAZADO registro de huella {id_}: {motivo}")
        doc.reference.delete()


def cargar_zonas(db):
    """Las zonas viven en la configuración de la app (documento bm160sync/config)."""
    try:
        doc = db.collection("bm160sync").document("config").get()
        if doc.exists:
            cfg = json.loads(doc.to_dict().get("value", "{}"))
            zonas = cfg.get("zonasCelular", []) or []
            return [z for z in zonas if z.get("lat") is not None and z.get("lng") is not None]
    except Exception as e:
        log(f"No pude leer las zonas: {e}")
    return None  # None = no se pudo leer (no rechazar por zona)


def cargar_clave_tablet(db):
    try:
        doc = db.collection("bm160sync").document("config").get()
        if doc.exists:
            return str(json.loads(doc.to_dict().get("value", "{}")).get("tabletClave", "") or "")
    except Exception as e:
        log(f"No pude leer la clave de la tablet: {e}")
    return None


def procesar_tablet(db, empleados, clave, ultimas):
    docs = list(db.collection("bm160sync_tablet").stream())
    n_ok = 0
    docs.sort(key=lambda d: (d.to_dict() or {}).get("creado") or datetime.fromtimestamp(0, tz=timezone.utc))
    for doc in docs:
        d = doc.to_dict() or {}
        id_ = str(d.get("id", "")).strip()
        creado = d.get("creado")
        motivo = None
        if not clave or d.get("k") != clave:
            motivo = "Tablet no autorizada (clave incorrecta)"
        elif not id_ or creado is None:
            motivo = "Datos incompletos"
        elif empleados and id_ not in empleados:
            motivo = "Número de empleado no existe"
        elif empleados and empleados[id_].get("activo") is False:
            motivo = "Empleado dado de baja"
        if motivo is None:
            local = creado.astimezone()
            ts = int(local.timestamp() * 1000)
            ant = ultimas.get(id_)
            if ant is not None and abs(ts - ant) < SEGUNDOS_MIN_ENTRE_CHECADAS * 1000:
                motivo = "Duplicada (menos de 1 minuto de la anterior)"
            else:
                ultimas[id_] = ts
        if motivo is None:
            nombre = (empleados.get(id_, {}).get("nombre") if empleados else None) or id_
            punch_id = f"{id_}_{ts}"
            db.collection("bm160sync_punches").document(punch_id).set({
                "id": id_, "nombre": nombre, "fecha": local.strftime("%Y-%m-%d"), "hora": local.strftime("%H:%M:%S"),
                "ts": ts, "origen": "celular", "zona": "TABLET", "dist": -1, "foto": True,
                "tipo": d.get("tipo") if d.get("tipo") in ("Entrada", "Salida") else "",
            })
            if d.get("foto"):
                db.collection("bm160sync_fotos").document(punch_id).set({"foto": d["foto"], "id": id_, "ts": ts})
            n_ok += 1
            log(f"OK  TABLET {id_} {nombre} {local.strftime('%Y-%m-%d %H:%M:%S')}")
        else:
            db.collection("bm160sync_rechazadas").add({"id": id_, "motivo": motivo, "creado": creado, "revisado": firestore.SERVER_TIMESTAMP})
            log(f"RECHAZADA TABLET {id_}: {motivo}")
        doc.reference.delete()
    return n_ok


MIS_CADA_MIN = 20     # cada cuántos minutos se actualiza "Mis checadas"
DIAS_MIS = 35         # cuántos días atrás se publican


def cargar_mis(db):
    """Enlaces personales: {numero_empleado: clave} y día de inicio de la semana de nómina (0=domingo)."""
    try:
        doc = db.collection("bm160sync").document("config").get()
        if doc.exists:
            cfg = json.loads(doc.to_dict().get("value", "{}"))
            toks = {str(k): str(v) for k, v in (cfg.get("misChecadas") or {}).items() if v and len(str(v)) >= 16}
            ini = cfg.get("diaInicioSemana")
            return toks, (int(ini) if ini is not None else 1)
    except Exception as e:
        log(f"No pude leer los enlaces de Mis checadas: {e}")
    return None, 1


def checadas_de(db, id_, desde_ms, hasta_ms):
    col = db.collection("bm160sync_punches")
    try:
        # los documentos se llaman "<id>_<ts>": se pide solo el rango de fechas de ESTE empleado
        q = col.where("__name__", ">=", col.document(f"{id_}_{desde_ms}")).where("__name__", "<=", col.document(f"{id_}_{hasta_ms}"))
        docs = [d.to_dict() or {} for d in q.stream()]
    except Exception as e:
        log(f"Consulta por rango falló ({e}); uso consulta completa para {id_}")
        docs = [d.to_dict() or {} for d in col.where("id", "==", id_).stream()]
    return [p for p in docs if str(p.get("id")) == id_ and desde_ms <= int(p.get("ts", 0)) <= hasta_ms]


def publicar_mis(db, empleados, tokens, ini_sem, cache):
    """Publica, por cada enlace personal, SOLO las checadas de ese trabajador (bm160sync_mis/<clave>)."""
    ahora = datetime.now()
    desde = (ahora - timedelta(days=DIAS_MIS)).replace(hour=0, minute=0, second=0, microsecond=0)
    desde_ms, hasta_ms = int(desde.timestamp() * 1000), int((ahora + timedelta(days=1)).timestamp() * 1000)
    for tok in [t for t in list(cache) if t not in tokens.values()]:
        db.collection("bm160sync_mis").document(tok).delete()
        cache.pop(tok, None)
        log("Enlace de Mis checadas quitado.")
    for id_, tok in tokens.items():
        try:
            pun = sorted(checadas_de(db, id_, desde_ms, hasta_ms), key=lambda p: p.get("ts", 0))
            dias = {}
            for p in pun:
                h = str(p.get("hora", ""))
                lst = dias.setdefault(str(p.get("fecha", "")), [])
                if h and h not in lst:
                    lst.append(h)
            nombre = (empleados.get(id_, {}).get("nombre") or "").strip()
            nombre = nombre.split(" ")[0].capitalize() if nombre else ""
            firma = json.dumps([dias, ini_sem, nombre], sort_keys=True)
            antes = cache.get(tok)
            if antes and antes[0] == firma and time.time() - antes[1] < 2 * 3600:
                continue
            db.collection("bm160sync_mis").document(tok).set({
                "id": id_, "nombre": nombre, "dias": dias, "ini": ini_sem,
                "act": ahora.strftime("%d/%m/%Y %H:%M"),
            })
            cache[tok] = (firma, time.time())
            log(f"Mis checadas publicado: {id_} {nombre} ({len(pun)} checadas)")
        except Exception as e:
            log(f"No pude publicar Mis checadas de {id_}: {e}")


def cargar_empleados(db):
    emp = {}
    for d in db.collection("bm160sync_employees").stream():
        x = d.to_dict() or {}
        emp[str(x.get("id", d.id))] = x
    return emp


def publicar_nombres(db, empleados):
    nombres = {}
    for id_, x in empleados.items():
        if x.get("activo") is False:
            continue
        nombre = (x.get("nombre") or "").strip()
        nombres[id_] = nombre.split(" ")[0].capitalize() if nombre else id_
    db.collection("bm160sync_public").document("empleados").set(
        {"nombres": nombres, "actualizado": firestore.SERVER_TIMESTAMP}
    )
    log(f"Lista pública de empleados actualizada ({len(nombres)}).")


def procesar(db, empleados, zonas, ultimas, usados=None):
    if usados is None:
        usados = set()
    pendientes = list(db.collection("bm160sync_mobile").stream())
    if not pendientes:
        return 0
    n_ok = 0
    # procesar en orden de llegada
    pendientes.sort(key=lambda d: (d.to_dict() or {}).get("creado") or datetime.fromtimestamp(0, tz=timezone.utc))
    for doc in pendientes:
        d = doc.to_dict() or {}
        id_ = str(d.get("id", "")).strip()
        creado = d.get("creado")
        motivo = None
        if not id_ or creado is None:
            motivo = "Datos incompletos"
        elif empleados and id_ not in empleados:
            motivo = "Número de empleado no existe"
        elif empleados and empleados[id_].get("activo") is False:
            motivo = "Empleado dado de baja"
        else:
            bdoc = db.collection("bm160sync_biometria").document(id_).get()
            bio = bdoc.to_dict() if bdoc.exists else None
            if not bio or bio.get("estado") != "aprobada":
                motivo = "Sin huella/rostro aprobado"
            else:
                motivo = verificar_bio(bio, d, usados)
        if motivo is None:
            lat, lng = d.get("lat"), d.get("lng")
            if zonas:
                try:
                    mejor = min(((distancia_m(lat, lng, z["lat"], z["lng"]), z) for z in zonas), key=lambda t: t[0])
                    if mejor[0] > float(mejor[1].get("radio", 150)):
                        motivo = f"Fuera de zona ({round(mejor[0])} m de {mejor[1].get('nombre','')})"
                except Exception:
                    motivo = "Ubicación inválida"

        if motivo is None:
            local = creado.astimezone()  # hora del servidor, en la zona horaria de esta computadora
            ts = int(local.timestamp() * 1000)
            ant = ultimas.get(id_)
            if ant is not None and abs(ts - ant) < SEGUNDOS_MIN_ENTRE_CHECADAS * 1000:
                motivo = "Duplicada (menos de 1 minuto de la anterior)"
            else:
                ultimas[id_] = ts

        if motivo is None:
            nombre = (empleados.get(id_, {}).get("nombre") if empleados else None) or id_
            punch_id = f"{id_}_{ts}"
            db.collection("bm160sync_punches").document(punch_id).set({
                "id": id_,
                "nombre": nombre,
                "fecha": local.strftime("%Y-%m-%d"),
                "hora": local.strftime("%H:%M:%S"),
                "ts": ts,
                "origen": "celular",
                "zona": d.get("zona", ""),
                "dist": d.get("dist", -1),
                "acc": d.get("acc", 0),
                "lat": d.get("lat"),
                "lng": d.get("lng"),
                "foto": True,
                "dev": d.get("dev", ""),
                "mod": d.get("mod", ""),
                "tipo": d.get("tipo") if d.get("tipo") in ("Entrada", "Salida") else "",
            })
            if d.get("foto"):
                db.collection("bm160sync_fotos").document(punch_id).set({"foto": d["foto"], "id": id_, "ts": ts})
            n_ok += 1
            log(f"OK  {id_} {nombre} {local.strftime('%Y-%m-%d %H:%M:%S')} ({d.get('zona','sin zona')})")
        else:
            db.collection("bm160sync_rechazadas").add({
                "id": id_, "motivo": motivo, "lat": d.get("lat"), "lng": d.get("lng"),
                "acc": d.get("acc"), "creado": creado, "revisado": firestore.SERVER_TIMESTAMP,
            })
            log(f"RECHAZADA  {id_}: {motivo}")
        doc.reference.delete()
    return n_ok


def main():
    db = conectar()
    empleados, t_emp = {}, 0
    zonas, t_zon = None, 0
    clave_tablet = None
    mis_tokens, mis_ini, t_mis, mis_cache = {}, 1, 0, {}
    ultimas = {}
    usados = set()
    log("Procesador de checadas por celular iniciado. Ctrl+C para detener.")
    while True:
        try:
            ahora = time.time()
            if ahora - t_emp > REFRESCAR_EMPLEADOS_MIN * 60:
                empleados = cargar_empleados(db)
                publicar_nombres(db, empleados)
                t_emp = ahora
            if ahora - t_zon > REFRESCAR_ZONAS_MIN * 60:
                zonas = cargar_zonas(db)
                clave_tablet = cargar_clave_tablet(db)
                nuevos, mis_ini = cargar_mis(db)
                if nuevos is not None:
                    if nuevos != mis_tokens:
                        t_mis = 0
                    mis_tokens = nuevos
                t_zon = ahora
            if mis_tokens or mis_cache:
                if ahora - t_mis > MIS_CADA_MIN * 60:
                    publicar_mis(db, empleados, mis_tokens, mis_ini, mis_cache)
                    t_mis = ahora
            procesar_registros(db, empleados)
            nt = procesar_tablet(db, empleados, clave_tablet, ultimas)
            if nt:
                log(f"{nt} checada(s) nueva(s) por tablet.")
            n = procesar(db, empleados, zonas, ultimas, usados)
            if n:
                log(f"{n} checada(s) nueva(s) por celular.")
        except Exception as e:
            log(f"Error (se reintenta en un minuto): {e}")
        time.sleep(INTERVALO_SEGUNDOS)


if __name__ == "__main__":
    main()
