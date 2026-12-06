import { useCallback, useEffect, useState } from "react";
import styles from "./VorgaengeApp.module.css";
import { regionLocale, i18n, useTranslation } from "@claraos/core";
import { Markdown } from "../../Chat/Markdown";

/**
 * Cases — business processes the assistant works through on its own
 * (API: routers/vorgaenge.py). Reading and drafts run unattended; binding steps
 * show up here as approval cards with the facts behind them, unless they stay
 * within a limit the user set. Every step of a case is in its log.
 */

interface Vorschau {
  betrag?: number; kunde?: string; lieferant?: string; nummer?: string; link?: string; sperren?: string[];
  positionen?: Array<Record<string, unknown>>;
}
interface Vorschlag {
  modul: string; werkzeug: string; argumente: Record<string, unknown>; status: string;
  vorschau?: Vorschau; grund?: string;
}
interface Freigabe {
  id: string; gestartet: string; frist: string | null; vorgang_id: string | null;
  vorgang_titel?: string | null; status: string; vorschlaege: Vorschlag[];
}
interface Schritt {
  id: number; zeit: string; akteur: "assistent" | "mensch" | "system"; art: string;
  modul: string | null; werkzeug: string | null; argumente: Record<string, unknown> | null;
  ergebnis: string | null; ok: boolean | null;
}
interface Vorgang {
  id: string; art: string; titel: string; status: string; quelle: string | null;
  ergebnis: string | null; erstellt: string; geaendert: string; beendet: string | null; eingriffe?: number;
  auftrag?: string; schritte?: Schritt[]; freigaben?: Freigabe[];
}
interface Kennzahlen {
  gesamt: number; fertig: number; wartet: number; fehler: number; ohne_eingriff: number;
  anteil_ohne_eingriff: number | null; eingriffe_je_vorgang: number | null;
  anteil_abgelehnt: number | null; median_durchlauf_sekunden: number | null;
}
interface Grenze { schluessel: string; beschreibung: string; werkzeuge: string[]; wert: number }
interface Eingang {
  id: string; name: string; art: string; auftrag: string; module: string[]; aktiv: boolean;
  erstellt: string; letzter_eingang: string | null; postfach?: string | null;
}

const STATUS = new Set(["neu", "laeuft", "wartet", "fertig", "fehler", "abgebrochen"]);

async function api<T>(path: string, init?: RequestInit, basis = "/api/claraos/vorgaenge"): Promise<T> {
  const r = await fetch(`${basis}${path}`, {
    ...init, headers: { "Content-Type": "application/json", ...(init?.headers || {}) },
  });
  if (!r.ok) {
    const d = await r.json().catch(() => ({}));
    throw new Error(typeof d.detail === "string" ? d.detail : i18n.t("vorgaenge:error", { status: r.status }));
  }
  return r.json();
}

function zeit(iso: string): string {
  return new Date(iso).toLocaleString(regionLocale(), { dateStyle: "short", timeStyle: "short" });
}
function geld(n: number): string {
  return n.toLocaleString(regionLocale(), { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}
function dauer(sek: number): string {
  if (sek < 90) return `${sek} s`;
  if (sek < 5400) return `${Math.round(sek / 60)} min`;
  if (sek < 172800) return `${(sek / 3600).toLocaleString(regionLocale(), { maximumFractionDigits: 1 })} h`;
  return `${Math.round(sek / 86400)} d`;
}
function prozent(n: number | null, leer: string): string {
  return n === null ? leer : `${Math.round(n * 100)} %`;
}
function kurz(text: string | null, n = 400): string {
  if (!text) return "";
  return text.length > n ? `${text.slice(0, n)} …` : text;
}
/** The assistant ends a round with a control line ("STAND: wartet") and likes to frame
 *  it with rules; the status is shown as a badge, so neither belongs in the text. */
function ohneMarke(text: string): string {
  return text.split("\n")
    .filter((z) => !/^\W*STAND:\s*[\wäöüß]+\W*$/i.test(z) && !/^\s*-{3,}\s*$/.test(z))
    .join("\n").trim();
}
/** A log line is one small line of plain text: the assistant's emphasis and heading
 *  marks are dropped there (the result above the log is typeset in full). */
function schlicht(text: string): string {
  return text.replace(/\*\*|__|`/g, "").replace(/^\s*#+\s*/gm, "").replace(/\n{2,}/g, "\n");
}
/** One step's outcome as people read it: the business facts of a tool's answer as a
 *  line (number, partner, amount, state), free text as it is. `roh` is the answer
 *  itself when it was structured — shown on request. */
function fakten(ergebnis: string | null, wort: (k: string) => string): { zeile: string; roh: string | null } {
  if (!ergebnis) return { zeile: "", roh: null };
  let d: unknown;
  try { d = JSON.parse(ergebnis); } catch { return { zeile: kurz(schlicht(ohneMarke(ergebnis))), roh: null }; }
  if (!d || typeof d !== "object" || Array.isArray(d)) return { zeile: kurz(ergebnis), roh: null };
  const aussen = d as Record<string, unknown>;
  const o = (aussen.vorschau && typeof aussen.vorschau === "object" ? aussen.vorschau : aussen) as Record<string, unknown>;
  const text = (k: string) => (typeof o[k] === "string" && o[k] ? String(o[k]) : typeof aussen[k] === "string" && aussen[k] ? String(aussen[k]) : "");
  const zahl = (k: string) => (typeof o[k] === "number" ? (o[k] as number) : null);
  const teile: string[] = [];
  if (text("nummer")) teile.push(text("nummer"));
  if (text("lieferant")) teile.push(`${wort("supplier")}: ${text("lieferant")}`);
  else if (text("kunde")) teile.push(`${wort("customer")}: ${text("kunde")}`);
  if (text("absender")) teile.push(text("absender"));
  if (text("betreff")) teile.push(`„${text("betreff")}“`);
  if (text("text")) teile.push(kurz(text("text").replace(/\s+/g, " "), 200));
  const betrag = zahl("netto") ?? zahl("betrag");
  if (betrag !== null) teile.push(`${wort("amount")}: ${geld(betrag)}`);
  if (text("status")) teile.push(text("status"));
  if (text("grund")) teile.push(text("grund"));
  if (text("hinweis")) teile.push(text("hinweis"));
  if (text("error")) teile.push(text("error"));
  if (Array.isArray(o.sperren) && o.sperren.length) teile.push(o.sperren.map(String).join("; "));
  return { zeile: kurz(teile.join(" · ")), roh: JSON.stringify(d, null, 1).slice(0, 4000) };
}

export function VorgaengeApp() {
  const { t } = useTranslation("vorgaenge");
  const [reiter, setReiter] = useState<"cases" | "limits" | "inlets">("cases");
  const [fehler, setFehler] = useState<string | null>(null);
  const [hinweis, setHinweis] = useState<string | null>(null);
  const [kz, setKz] = useState<Kennzahlen | null>(null);
  const [freigaben, setFreigaben] = useState<Freigabe[]>([]);
  const [liste, setListe] = useState<Vorgang[]>([]);
  const [offen, setOffen] = useState<string | null>(null);
  const [einer, setEiner] = useState<Vorgang | null>(null);
  const [lesenZeigen, setLesenZeigen] = useState(false);
  const [antwort, setAntwort] = useState("");
  const [grenzen, setGrenzen] = useState<Grenze[]>([]);
  const [eingaenge, setEingaenge] = useState<Eingang[]>([]);
  const [form, setForm] = useState<{ name: string; auftrag: string; module: string; postfach: string } | null>(null);
  const [beschaeftigt, setBeschaeftigt] = useState<string | null>(null);

  const laden = useCallback(async () => {
    try {
      const [f, l, k] = await Promise.all([
        api<Freigabe[]>("/freigaben"), api<Vorgang[]>(""), api<Kennzahlen>("/kennzahlen"),
      ]);
      setFreigaben(f); setListe(l); setKz(k);
    } catch (e) { setFehler((e as Error).message); }
  }, []);
  useEffect(() => {
    laden();
    const timer = setInterval(laden, 10_000);
    return () => clearInterval(timer);
  }, [laden]);

  const einenLaden = useCallback(async (id: string) => {
    try { setEiner(await api<Vorgang>(`/${id}`)); } catch (e) { setFehler((e as Error).message); }
  }, []);
  useEffect(() => {
    if (!offen) { setEiner(null); return; }
    einenLaden(offen);
    const timer = setInterval(() => einenLaden(offen), 6_000);
    return () => clearInterval(timer);
  }, [offen, einenLaden]);

  useEffect(() => {
    if (reiter === "limits") api<Grenze[]>("/grenzen").then(setGrenzen).catch((e) => setFehler((e as Error).message));
    if (reiter === "inlets") api<Eingang[]>("/eingaenge").then(setEingaenge).catch((e) => setFehler((e as Error).message));
  }, [reiter]);

  async function entscheiden(f: Freigabe, index: number, freigeben: boolean) {
    const marke = `${f.id}:${index}`;
    if (beschaeftigt) return;
    setBeschaeftigt(marke); setFehler(null);
    try {
      await api(`/laeufe/${f.id}/vorschlaege/${index}`, { method: "POST", body: JSON.stringify({ freigeben }) },
        "/api/claraos/routinen");
    } catch (e) { setFehler((e as Error).message); }
    setBeschaeftigt(null);
    laden();
    if (offen) einenLaden(offen);
  }

  async function antworten(v: Vorgang) {
    if (!antwort.trim()) return;
    try {
      await api(`/${v.id}/hinweis`, { method: "POST", body: JSON.stringify({ text: antwort.trim() }) });
      setAntwort(""); einenLaden(v.id); laden();
    } catch (e) { setFehler((e as Error).message); }
  }

  async function abbrechen(v: Vorgang) {
    if (!window.confirm(t("confirmCancel", { title: v.titel }))) return;
    await api(`/${v.id}/abbrechen`, { method: "POST" }).catch((e) => setFehler((e as Error).message));
    laden(); einenLaden(v.id);
  }

  async function grenzeSpeichern(g: Grenze) {
    try {
      await api(`/grenzen/${g.schluessel}`, { method: "PUT", body: JSON.stringify({ wert: g.wert }) });
      setHinweis(t("saved"));
    } catch (e) { setFehler((e as Error).message); }
  }

  async function eingangAnlegen() {
    if (!form) return;
    setFehler(null);
    try {
      await api<Eingang>("/eingaenge", {
        method: "POST",
        body: JSON.stringify({
          name: form.name.trim(), auftrag: form.auftrag.trim(),
          module: form.module.split(",").map((m) => m.trim()).filter(Boolean),
          postfach: form.postfach.trim(),
        }),
      });
      setForm(null);
      setEingaenge(await api<Eingang[]>("/eingaenge"));
    } catch (e) { setFehler((e as Error).message); }
  }

  async function eingangSchalten(e: Eingang) {
    await api(`/eingaenge/${e.id}`, { method: "PATCH" }).catch((x) => setFehler((x as Error).message));
    setEingaenge(await api<Eingang[]>("/eingaenge"));
  }

  async function eingangLoeschen(e: Eingang) {
    if (!window.confirm(t("confirmDeleteInlet", { name: e.name }))) return;
    await api(`/eingaenge/${e.id}`, { method: "DELETE" }).catch((x) => setFehler((x as Error).message));
    setEingaenge(await api<Eingang[]>("/eingaenge"));
  }

  const karte = (f: Freigabe, v: Vorschlag, i: number) => {
    const vs = v.vorschau || {};
    const ueber = f.frist ? new Date(f.frist).getTime() < Date.now() : false;
    return (
      <div key={`${f.id}:${i}`} className={styles.freigabe}>
        <div className={styles.freigabekopf}>
          <strong>{v.werkzeug.replace(/_/g, " ")}</strong>
          <span>{f.vorgang_titel || t("fromChat")} · {zeit(f.gestartet)}</span>
        </div>
        <dl className={styles.fakten}>
          {vs.nummer && <><dt>#</dt><dd>{vs.nummer}</dd></>}
          {vs.lieferant
            ? <><dt>{t("supplier")}</dt><dd>{vs.lieferant}</dd></>
            : vs.kunde && <><dt>{t("customer")}</dt><dd>{vs.kunde}</dd></>}
          {typeof vs.betrag === "number" && <><dt>{t("amount")}</dt><dd>{geld(vs.betrag)}</dd></>}
          {v.grund && <><dt>{t("reason")}</dt><dd>{v.grund}</dd></>}
          {f.frist && <><dt>{t("deadline")}</dt><dd className={ueber ? styles.ueber : ""}>{zeit(f.frist)}{ueber ? ` · ${t("overdue")}` : ""}</dd></>}
        </dl>
        {vs.sperren && vs.sperren.length > 0 && (
          <div className={styles.sperren}>
            <span>{t("blockers")}</span>
            <ul>{vs.sperren.map((s, k) => <li key={k}>{s}</li>)}</ul>
          </div>
        )}
        <details>
          <summary>{t("details")}</summary>
          <pre>{JSON.stringify({ argumente: v.argumente, positionen: vs.positionen }, null, 1).slice(0, 2400)}</pre>
        </details>
        {v.status === "offen" ? (
          <div className={styles.knoepfe}>
            <button className={styles.primaer} disabled={!!beschaeftigt} onClick={() => entscheiden(f, i, true)}>{t("approve")}</button>
            <button disabled={!!beschaeftigt} onClick={() => entscheiden(f, i, false)}>{t("discard")}</button>
            {vs.link && <a href={vs.link} target="_blank" rel="noreferrer">{t("open")}</a>}
          </div>
        ) : <span className={styles.vstatus}>{v.status}</span>}
      </div>
    );
  };

  const wartend = freigaben.flatMap((f) => f.vorschlaege.map((v, i) => ({ f, v, i })))
    .filter((x) => x.v.status === "offen" || x.v.status === "in_arbeit");
  const schritte = (einer?.schritte || []).filter((s) => lesenZeigen || s.art !== "lesen");

  return (
    <div className={styles.app}>
      <header className={styles.kopf}>
        <h2>{t("title")}</h2>
        <div className={styles.reiter}>
          {(["cases", "limits", "inlets"] as const).map((r) => (
            <button key={r} className={reiter === r ? styles.aktiv : ""} onClick={() => setReiter(r)}>{t(`tabs.${r}`)}</button>
          ))}
        </div>
      </header>
      {fehler && <p className={styles.fehler} role="alert" onClick={() => setFehler(null)}>{fehler}</p>}
      {hinweis && <p className={styles.hinweis} onClick={() => setHinweis(null)}>{hinweis}</p>}

      {reiter === "cases" && (
        <>
          <p className={styles.erklaerung}>{t("intro")}</p>
          {kz && kz.gesamt > 0 && (
            <div className={styles.kennzahlen}>
              <div><strong>{kz.gesamt}</strong><span>{t("kpi.total")}</span></div>
              <div><strong>{prozent(kz.anteil_ohne_eingriff, t("kpi.none"))}</strong><span>{t("kpi.touchless")}</span></div>
              <div><strong>{kz.eingriffe_je_vorgang === null ? t("kpi.none") : kz.eingriffe_je_vorgang.toLocaleString(regionLocale())}</strong><span>{t("kpi.touches")}</span></div>
              <div><strong>{kz.median_durchlauf_sekunden === null ? t("kpi.none") : dauer(kz.median_durchlauf_sekunden)}</strong><span>{t("kpi.median")}</span></div>
              <div><strong>{prozent(kz.anteil_abgelehnt, t("kpi.none"))}</strong><span>{t("kpi.rejected")}</span></div>
            </div>
          )}

          {wartend.length > 0 && (
            <div className={styles.karte}>
              <h3 className={styles.abschnitt}>{t("waiting")}</h3>
              {wartend.map((x) => karte(x.f, x.v, x.i))}
            </div>
          )}

          {liste.length === 0 && <p className={styles.leer}>{t("empty")}</p>}
          {liste.map((v) => (
            <div key={v.id} className={styles.karte}>
              <button className={styles.titel} onClick={() => setOffen(offen === v.id ? null : v.id)}>
                <strong>{v.titel}</strong>
                <span>
                  <em className={`${styles.status} ${styles["s_" + v.status] || ""}`}>{STATUS.has(v.status) ? t(`status.${v.status}`) : v.status}</em>
                  {" · "}{zeit(v.erstellt)}{v.quelle ? ` · ${v.quelle}` : ""}{" · "}{t("touchCount", { count: v.eingriffe ?? 0 })}
                </span>
              </button>
              {offen === v.id && einer && einer.id === v.id && (
                <div className={styles.laeufe}>
                  {einer.ergebnis && ohneMarke(einer.ergebnis) && (
                    <div className={styles.ergebnis}><Markdown text={ohneMarke(einer.ergebnis)} /></div>
                  )}
                  <label className={styles.schalter}>
                    <input type="checkbox" checked={lesenZeigen} onChange={(e) => setLesenZeigen(e.target.checked)} /> {t("showReads")}
                  </label>
                  <ol className={styles.protokoll}>
                    {schritte.map((s) => {
                      const f = s.art === "lesen" ? { zeile: "", roh: null } : fakten(s.ergebnis, t);
                      return (
                        <li key={s.id} className={`${styles["a_" + s.akteur] || ""} ${s.ok === false ? styles.schrittfehler : ""}`}>
                          <span className={styles.schrittzeit}>{zeit(s.zeit)}</span>
                          <span className={styles.schrittwer}>{t(`actor.${s.akteur}`)}</span>
                          <span className={styles.schrittwas}>
                            <strong>{t(`step.${s.art}`, { defaultValue: s.art })}</strong>
                            {s.werkzeug ? ` · ${s.werkzeug.replace(/_/g, " ")}` : ""}
                            {f.zeile && <small>{f.zeile}</small>}
                            {f.roh && (
                              <details className={styles.roh}>
                                <summary>{t("details")}</summary>
                                <pre>{f.roh}</pre>
                              </details>
                            )}
                          </span>
                        </li>
                      );
                    })}
                  </ol>
                  {einer.status === "wartet" && (
                    <div className={styles.antwort}>
                      <label>{t("answer")}
                        <textarea rows={2} value={antwort} maxLength={4000} placeholder={t("answerPlaceholder")}
                          onChange={(e) => setAntwort(e.target.value)} />
                      </label>
                      <div className={styles.knoepfe}>
                        <button className={styles.primaer} disabled={!antwort.trim()} onClick={() => antworten(einer)}>{t("send")}</button>
                      </div>
                    </div>
                  )}
                  {!["fertig", "abgebrochen"].includes(einer.status) && (
                    <div className={styles.knoepfe}>
                      <button className={styles.gefahr} onClick={() => abbrechen(einer)}>{t("cancelCase")}</button>
                    </div>
                  )}
                </div>
              )}
            </div>
          ))}
        </>
      )}

      {reiter === "limits" && (
        <>
          <p className={styles.erklaerung}>{t("limitsIntro")}</p>
          {grenzen.length === 0 && <p className={styles.leer}>{t("noLimits")}</p>}
          {grenzen.map((g, i) => (
            <div key={g.schluessel} className={styles.karte}>
              <strong>{g.schluessel.replace(/_/g, " ")}</strong>
              {g.beschreibung && <p className={styles.erklaerung}>{g.beschreibung}</p>}
              <p className={styles.erklaerung}>{t("limitTools")}: {g.werkzeuge.join(", ")}</p>
              <div className={styles.zeile}>
                <input type="number" min={0} step={50} value={g.wert}
                  onChange={(e) => setGrenzen(grenzen.map((x, k) => (k === i ? { ...x, wert: Math.max(0, Number(e.target.value) || 0) } : x)))} />
                <button className={styles.primaer} onClick={() => grenzeSpeichern(g)}>{t("save")}</button>
              </div>
            </div>
          ))}
        </>
      )}

      {reiter === "inlets" && (
        <>
          <p className={styles.erklaerung}>{t("inletsIntro")}</p>
          {!form && <div className={styles.knoepfe}><button className={styles.primaer} onClick={() => setForm({ name: "", auftrag: "", module: "odoo", postfach: "INBOX" })}>{t("newInlet")}</button></div>}
          {form && (
            <div className={styles.karte}>
              <label>{t("inletName")}<input value={form.name} maxLength={80} onChange={(e) => setForm({ ...form, name: e.target.value })} /></label>
              <label>{t("inletTask")}
                <textarea rows={6} value={form.auftrag} maxLength={6000} onChange={(e) => setForm({ ...form, auftrag: e.target.value })} />
              </label>
              <label>{t("inletModules")}<input value={form.module} onChange={(e) => setForm({ ...form, module: e.target.value })} /></label>
              <label>{t("inletMailbox")}<input value={form.postfach} maxLength={120} placeholder={t("inletMailboxPlaceholder")} onChange={(e) => setForm({ ...form, postfach: e.target.value })} /></label>
              <div className={styles.knoepfe}>
                <button className={styles.primaer} disabled={!form.name.trim() || form.auftrag.trim().length < 10 || !form.module.trim() || !form.postfach.trim()} onClick={eingangAnlegen}>{t("create")}</button>
                <button onClick={() => setForm(null)}>{t("cancel")}</button>
              </div>
            </div>
          )}
          {eingaenge.length === 0 && !form && <p className={styles.leer}>{t("noInlets")}</p>}
          {eingaenge.map((e) => (
            <div key={e.id} className={`${styles.karte} ${e.aktiv ? "" : styles.pausiert}`}>
              <div className={styles.kopfzeile}>
                <div className={styles.titel}>
                  <strong>{e.name}</strong>
                  <span>{e.aktiv ? t("active") : t("inactive")} · {e.module.join(", ")} · {t("lastEvent")}: {e.letzter_eingang ? zeit(e.letzter_eingang) : t("never")}</span>
                </div>
                <div className={styles.knoepfe}>
                  <button onClick={() => eingangSchalten(e)}>{e.aktiv ? t("switchOff") : t("switchOn")}</button>
                  <button className={styles.gefahr} onClick={() => eingangLoeschen(e)}>{t("delete")}</button>
                </div>
              </div>
              <p className={styles.auftrag}>{e.auftrag}</p>
              {e.postfach && <p className={styles.erklaerung}>{t("mailbox")}: {e.postfach}</p>}
            </div>
          ))}
        </>
      )}
    </div>
  );
}

export default VorgaengeApp;
