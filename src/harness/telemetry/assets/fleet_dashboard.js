/* Dashboard de consommation de la flotte — agrégation, graphiques, filtres.
 *
 * RÈGLE DIRECTRICE, dont tout le reste découle :
 *
 *   Ce fichier n'applique JAMAIS un tarif et ne touche JAMAIS la colonne de
 *   coût du collecteur. Il additionne des montants que Python a déjà
 *   revalorisés, enregistrement par enregistrement.
 *
 * C'est ce qui permet de filtrer sans rouvrir la porte par laquelle le
 * dashboard de codeburn se trompe : filtrer est une sélection de
 * sous-ensemble suivie d'une somme, et une somme de montants justes est juste.
 * À l'état « tous comptes, toute la période », chaque chiffre retombe au
 * centime sur celui du PDF.
 *
 * Corollaire d'implémentation : les sommes se font dans l'ordre du payload,
 * qui est l'ordre d'itération de Python. Deux additions flottantes dans le
 * même ordre donnent le même bit. Ne pas réordonner les tableaux du payload.
 *
 * Le module s'exporte sous node pour être testé (tests/js/run_js_tests.mjs) et
 * reste inerte dans le navigateur au-delà de son initialisation.
 */

var FleetDash = (function () {
  'use strict';

  /* ══ Formateurs — jumeaux de harness.telemetry.usage_render ══════ */

  var NBSP = ' ';
  var TIRET = '—';

  /* Décomposition IEEE754 : |x| = m × 2^e, exactement, m et e entiers.
   * Nécessaire parce que Python arrondit au pair le plus proche sur la valeur
   * binaire exacte, là où toFixed diverge sur les égalités parfaites :
   * (0.125).toFixed(2) donne « 0.13 », Python donne « 0,12 ». */
  var _view = new DataView(new ArrayBuffer(8));

  function decompose(x) {
    _view.setFloat64(0, x);
    var hi = _view.getUint32(0), lo = _view.getUint32(4);
    var exp = (hi >>> 20) & 0x7ff;
    var m = (BigInt(hi & 0xfffff) << 32n) | BigInt(lo);
    if (exp === 0) { exp = 1; } else { m |= 1n << 52n; }
    return { m: m, e: exp - 1075 };
  }

  var TEN = [1n, 10n, 100n, 1000n, 10000n, 100000n, 1000000n];

  function pow10(d) { return d < TEN.length ? TEN[d] : 10n ** BigInt(d); }

  /* Arrondi au pair le plus proche de num/den × 10^d, en entier exact. */
  function roundRatio(num, den, d) {
    num = num * pow10(d);
    var q = num / den, r = num - q * den, deux = r * 2n;
    if (deux > den || (deux === den && (q & 1n) === 1n)) q += 1n;
    return q;
  }

  /* Chaîne décimale d'un entier mis à l'échelle 10^d, séparateurs à la
   * française. `group` reproduit le « , » du gabarit Python : présent pour
   * fmt_usd et fmt_int, absent pour fmt_pct et les décimales de fmt_tokens. */
  function renderScaled(n, d, negatif, group, sep) {
    var chiffres = n.toString();
    while (chiffres.length <= d) chiffres = '0' + chiffres;
    var entier = chiffres.slice(0, chiffres.length - d);
    var frac = d ? chiffres.slice(chiffres.length - d) : '';
    if (group) entier = entier.replace(/\B(?=(\d{3})+(?!\d))/g, sep || NBSP);
    return (negatif ? '-' : '') + entier + (d ? ',' + frac : '');
  }

  /* Équivalent exact de f"{x:,.Nf}" suivi des substitutions françaises. */
  function fixed(x, d, group, sep) {
    if (!isFinite(x)) return TIRET;
    var negatif = x < 0 || Object.is(x, -0);
    var a = Math.abs(x), parts = decompose(a), n;
    if (parts.e >= 0) n = roundRatio(parts.m << BigInt(parts.e), 1n, d);
    else n = roundRatio(parts.m, 1n << BigInt(-parts.e), d);
    return renderScaled(n, d, negatif, group, sep);
  }

  function fmtInt(v) {
    if (v === null || v === undefined || !isFinite(v)) return TIRET;
    return fixed(Math.trunc(v), 0, true);
  }

  function fmtUsd(v, d) {
    if (v === null || v === undefined || !isFinite(v)) return TIRET;
    return fixed(v, d === undefined ? 2 : d, true) + ' $';
  }

  function fmtPct(v, d) {
    if (v === null || v === undefined || !isFinite(v)) return TIRET;
    return fixed(v, d === undefined ? 1 : d, false) + ' %';
  }

  function fmtTokens(v) {
    if (v === null || v === undefined || !isFinite(v)) return TIRET;
    v = Number(v);
    /* Le séparateur de milliers s'applique aussi à la mantisse : au-delà du
     * milliard, « 1229,6 M » se lisait sans le groupement que tout le reste du
     * rapport emploie, et un lecteur pressé y voyait 122 millions. */
    if (Math.abs(v) >= 1e6) return fixed(v / 1e6, 1, true) + ' M';
    if (Math.abs(v) >= 1e3) return fixed(v / 1e3, 1, true) + ' k';
    return fmtInt(v);
  }

  /* Jumeau de _fmt_ratio : au-delà de dix, les décimales affichent une
   * précision que la reconstitution de coût n'a pas. Le séparateur de
   * milliers y est une espace ordinaire, comme dans le rapport. */
  function fmtRatio(v, unite) {
    if (v === null || v === undefined || !isFinite(v)) return TIRET;
    return fixed(v, Math.abs(v) >= 10 ? 0 : 2, true, ' ') + (unite || '');
  }

  var MOIS = {
    '01': 'janvier', '02': 'février', '03': 'mars', '04': 'avril',
    '05': 'mai', '06': 'juin', '07': 'juillet', '08': 'août',
    '09': 'septembre', '10': 'octobre', '11': 'novembre', '12': 'décembre'
  };

  function moisFr(iso) {
    var p = String(iso).split('-');
    return (MOIS[p[1]] || p[1] || '') + ' ' + p[0];
  }

  function deMois(iso) {
    var l = moisFr(iso);
    return 'aeiouâéèêî'.indexOf(l.charAt(0)) >= 0 ? "d'" + l : 'de ' + l;
  }

  function pluriel(n, sing, plur) {
    return Math.abs(n) <= 1 ? sing : (plur || sing + 's');
  }

  /* Jumeau de _mois_consecutifs : « 2026-04 » et « 2026-06 » ne se suivent pas,
   * même côte à côte. La trajectoire n'affiche que les mois porteurs d'activité —
   * mai 2026 est absent de la collecte, si bien qu'avril et juin étaient adjacents
   * dans le tableau et que leur rapport s'affichait sous l'intitulé « Variation ». */
  function moisConsecutifs(precedent, suivant) {
    var a = String(precedent).split('-'), b = String(suivant).split('-');
    var aa = parseInt(a[0], 10), am = parseInt(a[1], 10);
    var ba = parseInt(b[0], 10), bm = parseInt(b[1], 10);
    if (!isFinite(aa) || !isFinite(am) || !isFinite(ba) || !isFinite(bm)) return false;
    return (ba * 12 + bm) - (aa * 12 + am) === 1;
  }

  /* Jumeau de _ordre_de_grandeur : une reconduction sur douze mois affichée
   * « 21 684,39 $ » promet deux décimales là où l'incertitude se compte en
   * milliers. Arrondi au centième de la valeur — trois chiffres significatifs. */
  function ordreDeGrandeur(v) {
    if (v === null || v === undefined || !isFinite(v)) return TIRET;
    if (v <= 0) return fmtUsd(v, 0);
    var pas = Math.pow(10, Math.max(0, String(Math.floor(v)).length - 3));
    /* Arrondi par `fixed`, pas par Math.round : Python arrondit au pair et
     * Math.round arrondit vers le haut — deux résultats sur un .5 exact. */
    return fmtUsd(Number(fixed(v / pas, 0, false)) * pas, 0);
  }

  /* ══ Statistiques — jumeaux du module statistics de Python ══════════════ */

  function median(values) {
    var d = values.slice().sort(function (a, b) { return a - b; }), n = d.length;
    if (!n) return null;
    if (n % 2 === 1) return d[(n - 1) / 2];
    var i = n / 2;
    return (d[i - 1] + d[i]) / 2;
  }

  /* statistics.mean fait une somme rationnelle exacte avant de convertir : un
   * sum/n flottant en diffère parfois d'un ulp. La somme est donc reprise ici
   * en exact, et l'arrondi d'affichage se fait sur la fraction elle-même. */
  function exactSum(values) {
    var eMin = 0, i, p, ok = false;
    for (i = 0; i < values.length; i++) {
      if (!isFinite(values[i])) continue;
      p = decompose(Math.abs(values[i]));
      if (!ok || p.e < eMin) { eMin = p.e; ok = true; }
    }
    if (!ok) return { num: 0n, shift: 0 };
    var acc = 0n;
    for (i = 0; i < values.length; i++) {
      if (!isFinite(values[i])) continue;
      p = decompose(Math.abs(values[i]));
      var t = p.m << BigInt(p.e - eMin);
      acc += (values[i] < 0) ? -t : t;
    }
    return { num: acc, shift: -eMin };
  }

  /* Moyenne exacte, rendue directement en chaîne : on n'a jamais besoin du
   * double intermédiaire, seulement de son affichage. */
  function meanUsd(values, d) {
    if (!values.length) return TIRET;
    d = d === undefined ? 2 : d;
    var s = exactSum(values);
    var den = BigInt(values.length) << BigInt(s.shift);
    var neg = s.num < 0n;
    var n = roundRatio(neg ? -s.num : s.num, den, d);
    return renderScaled(n, d, neg, true) + ' $';
  }

  /* statistics.quantiles(data, n=10)[8], méthode exclusive. */
  function quantile9(values) {
    var d = values.slice().sort(function (a, b) { return a - b; });
    var ld = d.length;
    if (ld < 2) return null;
    var n = 10, m = ld + 1, i = 9;
    var j = Math.floor(i * m / n);
    if (j < 1) j = 1; else if (j > ld - 1) j = ld - 1;
    var delta = i * m - j * n;
    return (d[j - 1] * (n - delta) + d[j] * delta) / n;
  }

  /* ══ Utilitaires ════════════════════════════════════════════════════════ */

  function esc(s) {
    return String(s === null || s === undefined ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function safeDiv(a, b) { return b ? a / b : null; }

  function sumBy(list, key) {
    var t = 0;
    for (var i = 0; i < list.length; i++) t += list[i][key] || 0;
    return t;
  }

  /* ══ Filtrage ═══════════════════════════════════════════════════════════ */

  /* L'état est volontairement pauvre : un ensemble de comptes, une période.
   * Tout le reste se déduit. */
  /* L'état d'ouverture : tous les comptes, toute la période. « Tous » se dit
   * en énumérant les comptes, pas par une liste vide — une liste vide est une
   * sélection vide, et le dashboard doit alors dire qu'il n'a rien à montrer
   * plutôt que d'afficher un total nul. */
  function defaultState(payload) {
    return { users: payload.meta.users.slice(), period: 'all' };
  }

  function periodBounds(payload, state) {
    if (state.period === 'all') return null;
    if (state.period === 'rate') {
      var dates = payload.daily.map(function (r) { return r.d; })
        .filter(function (d) { return d.length >= 10; });
      if (!dates.length) return null;
      var fin = dates.reduce(function (a, b) { return a > b ? a : b; });
      var t = new Date(fin + 'T00:00:00Z');
      t.setUTCDate(t.getUTCDate() - (payload.meta.run_rate_days - 1));
      return { from: t.toISOString().slice(0, 10), to: fin, label: payload.meta.run_rate_days + ' derniers jours de la collecte' };
    }
    return { from: state.period + '-01', to: state.period + '-31', label: moisFr(state.period) };
  }

  function subset(payload, state) {
    var users = {}, i;
    for (i = 0; i < state.users.length; i++) users[state.users[i]] = true;
    var tous = state.users.length === payload.meta.users.length;
    var bornes = periodBounds(payload, state);

    function okUser(u) { return tous ? true : !!users[u]; }
    function okDate(d) {
      if (!bornes) return true;
      return d >= bornes.from && d <= bornes.to;
    }

    return {
      allUsers: tous,
      bounds: bornes,
      /* Les lignes globales ne sont retenues qu'à l'état « tous comptes » :
       * le collecteur ne sait pas à qui elles reviennent, donc les imputer à
       * une sélection serait inventer une attribution. */
      rows: payload.rows.filter(function (r) {
        return r.global ? tous : okUser(r.u);
      }),
      daily: payload.daily.filter(function (r) { return okUser(r.u) && okDate(r.d); }),
      activity: payload.activity.filter(function (r) { return okUser(r.u); }),
      sessions: payload.sessions.filter(function (r) {
        return okUser(r.u) && (!r.d ? !bornes : okDate(r.d));
      })
    };
  }

  /* ══ Agrégation ═════════════════════════════════════════════════════════ */

  function aggregateRows(rows) {
    var interne = 0, emprunte = 0, codeburn = 0, appels = 0, tokens = 0,
      recupere = 0, delta = 0, communInterne = 0, communCodeburn = 0, i, r;
    for (i = 0; i < rows.length; i++) {
      r = rows[i];
      codeburn += r.codeburn;
      appels += r.calls;
      tokens += r.total_tokens;
      if (r.priced) {
        interne += r.internal || 0;
        /* `recovered` est écrêté — c'est le chiffre du discours. `delta` ne
         * l'est pas : c'est lui qui fait que l'annexe s'additionne au centime,
         * écarts négatifs compris. Confondre les deux laissait deux cents de
         * décalage dans une section dont c'est tout l'objet. */
        recupere += Math.max(0, (r.internal || 0) - r.codeburn);
        delta += (r.internal || 0) - r.codeburn;
        if (r.codeburn > 0) {
          communInterne += r.internal || 0;
          communCodeburn += r.codeburn;
        }
      } else {
        emprunte += r.codeburn;
      }
    }
    return {
      internal: interne, borrowed: emprunte, fleet: interne + emprunte,
      codeburn: codeburn, calls: appels, tokens: tokens, recovered: recupere,
      delta_codeburn: delta,
      common_internal: communInterne, common_codeburn: communCodeburn,
      gap_pct: communCodeburn
        ? Math.abs(communInterne - communCodeburn) / communCodeburn * 100 : null
    };
  }

  /* `declared` : les appels du résumé par compte. Même arbitrage que le PDF —
   * le compte porte les appels que le résumé lui reconnaît, pas seulement ceux
   * qu'un modèle s'attribue, sinon la section 5 s'écarte de la section 1. */
  function byUser(rows, declared) {
    var m = new Map(), i, r, e;
    for (i = 0; i < rows.length; i++) {
      r = rows[i];
      if (r.global) continue;
      e = m.get(r.u);
      if (!e) {
        e = { user: r.u, cost: 0, borrowed: 0, codeburn: 0, calls: 0, tokens: 0, models: new Set(), unpriced: new Set() };
        m.set(r.u, e);
      }
      e.codeburn += r.codeburn;
      e.calls += r.calls;
      e.tokens += r.total_tokens;
      if (r.priced) { e.cost += r.internal || 0; e.models.add(r.key); }
      else { e.borrowed += r.codeburn; e.unpriced.add(r.key || r.label); }
    }
    m.forEach(function (e) {
      e.total = e.cost + e.borrowed;
      if (declared && declared[e.user]) e.calls = declared[e.user];
    });
    return m;
  }

  function byModel(rows) {
    var m = new Map(), i, r, k, e;
    for (i = 0; i < rows.length; i++) {
      r = rows[i];
      k = r.key || r.label;
      e = m.get(k);
      if (!e) {
        e = { model: k, cost: 0, codeburn: 0, calls: 0, tokens: 0, users: new Set(), priced: true, reason: '' };
        m.set(k, e);
      }
      e.codeburn += r.codeburn;
      e.calls += r.calls;
      e.tokens += r.total_tokens;
      e.users.add(r.u);
      if (r.priced) e.cost += r.internal || 0;
      else { e.priced = false; e.reason = r.reason; }
    }
    return m;
  }

  function desc(key) {
    return function (a, b) {
      return a[key] < b[key] ? 1 : (a[key] > b[key] ? -1 : 0);
    };
  }

  /* Fenêtre réellement couverte par la vue : la fenêtre mesurée, resserrée par
   * le filtre de période s'il y en a un. Sans fenêtre mesurée — collecte
   * ancienne, sans méta — aucun mois n'est marqué : mieux vaut ne rien dire
   * que de qualifier au hasard. */
  function effectiveWindow(meta, bornes) {
    var de = meta.window_from || '', a = meta.window_to || '';
    if (bornes) {
      if (bornes.from > de) de = bornes.from;
      if (a && bornes.to < a) a = bornes.to;
    }
    return { from: de, to: a };
  }

  /* Premier et dernier jour du mois « AAAA-MM ». Jumeau de `_month_bounds`. */
  function monthBounds(mois) {
    var an = parseInt(mois.slice(0, 4), 10), mo = parseInt(mois.slice(5, 7), 10);
    if (!an || !mo) return null;
    var fin = new Date(Date.UTC(an, mo, 1));
    fin.setUTCDate(fin.getUTCDate() - 1);
    return { from: mois + '-01', to: fin.toISOString().slice(0, 10) };
  }

  /* Jumeau exact de `monthly_trend` côté Python, y compris sur les deux points
   * qui l'ont fait diverger :
   *  - un mois est partiel dès que la fenêtre ne le couvre pas de son premier
   *    à son dernier jour — des deux côtés, pas seulement du dernier. Juin
   *    2026 ne porte qu'une journée de collecte : marqué complet, il servait
   *    de base à un « ×44 » qui ne mesurait que la troncature.
   *  - les sessions sont comptées distinctes, sur leur mois d'ouverture.
   *    Sommer la colonne `sessions` du détail quotidien recompte une session à
   *    cheval sur deux journées (392 contre 311 réelles). */
  function monthlyTrend(daily, sessions, winFrom, winTo) {
    var m = new Map(), i, r, e;
    for (i = 0; i < daily.length; i++) {
      r = daily[i];
      var mois = r.d.slice(0, 7);
      e = m.get(mois);
      if (!e) { e = { month: mois, cost: 0, calls: 0, sessions: 0, tokens: 0, jours: new Set() }; m.set(mois, e); }
      e.cost += r.cost; e.calls += r.calls; e.tokens += r.tokens;
      e.jours.add(r.d);
    }
    var parMois = new Map();
    (sessions || []).forEach(function (s) {
      if (!s.d || s.d.length < 7) return;
      var k = s.d.slice(0, 7);
      parMois.set(k, (parMois.get(k) || 0) + 1);
    });
    var out = Array.from(m.values()).sort(function (a, b) {
      return a.month < b.month ? -1 : (a.month > b.month ? 1 : 0);
    });
    out.forEach(function (e) {
      e.days = e.jours.size;
      e.last_date = e.jours.size ? Array.from(e.jours).sort().pop() : '';
      e.sessions = parMois.get(e.month) || 0;
      var b = monthBounds(e.month);
      e.partial = !!(b && winFrom && winTo && (winFrom > b.from || winTo < b.to));
    });
    return out;
  }

  /* `sessions` : les enregistrements de session, pour les compter distincts sur
   * la fenêtre. Sommer la colonne du détail quotidien recompte une session à
   * cheval sur deux journées, et donnait plus de sessions sur trente jours que
   * sur toute la collecte. */
  function runRate(daily, jours, sessions, meta) {
    var lignes = daily.filter(function (r) { return r.d.length >= 10; });
    if (!lignes.length) return null;
    var dernier = lignes.reduce(function (a, r) { return r.d > a ? r.d : a; }, '');
    var t = new Date(dernier + 'T00:00:00Z');
    t.setUTCDate(t.getUTCDate() - (jours - 1));
    var borne = t.toISOString().slice(0, 10);
    var f = lignes.filter(function (r) { return r.d >= borne; });
    if (!f.length) return null;
    var cout = sumBy(f, 'cost');
    var actifs = new Set(), comptes = new Set();
    f.forEach(function (r) { actifs.add(r.d); comptes.add(r.u); });
    var nb = 0;
    (sessions || []).forEach(function (s) {
      if (s.d && s.d >= borne && s.d <= dernier) nb += 1;
    });
    /* Jumeau du contre-point de `run_rate` : une moyenne sur trente jours est
     * muette sur sa propre pente, et la part du premier compte dit aussitôt
     * si la poussée est un régime ou un usage isolé. */
    var r7 = new Date(dernier + 'T00:00:00Z');
    r7.setUTCDate(r7.getUTCDate() - (meta.recent_days - 1));
    var rb = r7.toISOString().slice(0, 10);
    var rec = f.filter(function (r) { return r.d >= rb; });
    var rcout = sumBy(rec, 'cost'), parCompte = new Map();
    rec.forEach(function (r) {
      parCompte.set(r.u, (parCompte.get(r.u) || 0) + (r.cost || 0));
    });
    var tete = '', tetev = -1;
    parCompte.forEach(function (v, u) { if (v > tetev) { tetev = v; tete = u; } });
    return {
      cost: cout, calls: sumBy(f, 'calls'), sessions: nb,
      active_days: actifs.size, users: comptes.size,
      until: dernier, since: borne, monthly: cout / jours * 30,
      recent_since: rb, recent_cost: rcout,
      recent_monthly: rcout / meta.recent_days * 30,
      recent_users: parCompte.size,
      recent_top_user: parCompte.size ? tete : '',
      recent_top_share: rcout ? tetev / rcout : 0
    };
  }

  function activitySplit(records) {
    var m = new Map(), i, r, e;
    for (i = 0; i < records.length; i++) {
      r = records[i];
      e = m.get(r.a);
      if (!e) { e = { activity: r.a, cost: 0, turns: 0, users: new Set() }; m.set(r.a, e); }
      e.cost += r.cost; e.turns += r.turns; e.users.add(r.u);
    }
    return Array.from(m.values()).sort(desc('cost'));
  }

  function sessionEconomics(sessions, topN) {
    if (!sessions.length) return null;
    var couts = sessions.map(function (s) { return s.cost; })
      .sort(function (a, b) { return b - a; });
    /* La somme se fait dans l'ordre décroissant, comme le rapport : deux
     * additions flottantes dans le même ordre donnent le même bit. */
    var total = 0, i;
    for (i = 0; i < couts.length; i++) total += couts[i];
    var base = total || 1;
    var t10 = 0, t25 = 0;
    for (i = 0; i < Math.min(10, couts.length); i++) t10 += couts[i];
    for (i = 0; i < Math.min(25, couts.length); i++) t25 += couts[i];
    return {
      count: couts.length,
      total: total,
      values: couts,
      mean_text: meanUsd(couts),
      median: median(couts),
      max: couts[0],
      /* En deçà de dix sessions, le rapport retient le maximum plutôt qu'un
       * décile calculé sur trop peu de points. */
      p90: couts.length >= 10 ? quantile9(couts) : couts[0],
      top10_share: t10 / base * 100,
      top25_share: t25 / base * 100,
      turns: sumBy(sessions, 'turns'),
      top: sessions.slice().sort(desc('cost')).slice(0, topN)
    };
  }

  function cacheEconomics(rows) {
    var lu = 0, economie = 0, modeles = 0, i, r;
    for (i = 0; i < rows.length; i++) {
      r = rows[i];
      if (!r.priced || !r.cache_ok) continue;
      lu += r.tokens.cache_read;
      economie += r.cache_saved;
      modeles += 1;
    }
    if (!lu) return null;
    var entree = 0, ecriture = 0;
    for (i = 0; i < rows.length; i++) {
      entree += rows[i].tokens.input;
      ecriture += rows[i].tokens.cache_write_5m;
    }
    var plein = lu + entree + ecriture;
    return {
      cache_read: lu, input: entree, cache_write: ecriture,
      share: lu / plein * 100, saved: economie, models: modeles
    };
  }

  function modelUnitCosts(models) {
    var out = [];
    models.forEach(function (e) {
      if (!e.priced || !e.tokens) return;
      out.push({
        model: e.model, cost: e.cost, tokens: e.tokens, calls: e.calls,
        users: e.users, per_mtok: e.cost / e.tokens * 1e6
      });
    });
    return out.sort(desc('cost'));
  }

  /* Usage du harnais, restreint aux comptes retenus. La période ne s'y
   * applique pas : les transcripts ne couvrent pas la fenêtre du collecteur,
   * et croiser les deux donnerait un taux calculé sur des bases disjointes. */
  function harnessView(payload, state) {
    var h = payload.harness;
    if (!h) return null;
    var garder = {}, tous = state.users.length === payload.meta.users.length;
    state.users.forEach(function (u) { garder[u] = true; });
    var comptes = h.accounts.filter(function (a) { return tous || garder[a.user]; });
    if (!comptes.length) return null;

    var mensuel = new Map(), familles = new Map(), outils = new Map();
    var harnais = 0, direct = 0, autres = 0, natifs = 0, capital = 0, batch = 0;
    var sqlSessions = 0, conformes = 0, profondeur = new Set(), avecHarnais = 0;
    var derniere = '';

    comptes.forEach(function (a) {
      harnais += a.harness; direct += a.legacy; autres += a.other_mcp; natifs += a.native;
      capital += a.capitalisation; batch += a.batch;
      sqlSessions += a.sql_sessions; conformes += a.compliant_sessions;
      if (a.harness) avecHarnais += 1;
      if (a.last_seen && a.last_seen > derniere) derniere = a.last_seen;
      Object.keys(a.monthly).forEach(function (mois) {
        var e = mensuel.get(mois) || { month: mois, harnais: 0, direct: 0 };
        e.harnais += a.monthly[mois].harnais || 0;
        e.direct += a.monthly[mois].postgres_direct || 0;
        mensuel.set(mois, e);
      });
      Object.keys(a.families).forEach(function (f) {
        familles.set(f, (familles.get(f) || 0) + a.families[f]);
      });
      Object.keys(a.tools).forEach(function (t) {
        outils.set(t, (outils.get(t) || 0) + a.tools[t]);
        profondeur.add(t);
      });
    });

    var mois = Array.from(mensuel.values())
      .filter(function (e) { return e.harnais || e.direct; })
      .sort(function (a, b) { return a.month < b.month ? -1 : 1; });
    var partiel = false;
    if (mois.length && derniere.length >= 10) {
      var fin = mois[mois.length - 1].month;
      if (derniere.slice(0, 7) === fin) {
        var t = new Date(derniere + 'T00:00:00Z'), mm = t.getUTCMonth();
        t.setUTCDate(t.getUTCDate() + 1);
        partiel = t.getUTCMonth() === mm;
      }
    }
    var base = harnais + direct;
    /* « Désormais » qualifie le dernier mois, jamais le cumul : le cumul porte
     * la montée en charge, et confondre les deux faisait dire à cette section
     * qu'un tiers des accès passait par le harnais quand la section 1 en
     * annonçait la quasi-totalité. Les deux chiffres étaient justes ; un seul
     * des deux mots l'était. */
    var dernierMois = mois.length ? mois[mois.length - 1] : null;
    var baseDerniere = dernierMois ? dernierMois.harnais + dernierMois.direct : 0;
    return {
      accounts: comptes.slice().sort(desc('harness')),
      months: mois, partial: partiel,
      last_month: dernierMois ? dernierMois.month : '',
      last_rate: baseDerniere ? dernierMois.harnais / baseDerniere : null,
      harness: harnais, legacy: direct, other_mcp: autres, native: natifs,
      total: harnais + direct + autres + natifs,
      switchover: base ? harnais / base : null,
      depth: profondeur.size,
      compliance: sqlSessions ? conformes / sqlSessions : null,
      sql_sessions: sqlSessions,
      capitalisation: capital,
      batch_share: harnais ? batch / harnais : 0,
      families: Array.from(familles.entries())
        .map(function (kv) { return { name: kv[0], calls: kv[1] }; })
        .sort(desc('calls')),
      tools: Array.from(outils.entries())
        .map(function (kv) { return { name: kv[0], calls: kv[1] }; })
        .sort(desc('calls')),
      users_with_harness: avecHarnais
    };
  }

  /* Un seul point d'entrée de calcul : le rendu ne dérive plus rien. */
  function compute(payload, state) {
    var s = subset(payload, state);
    var rows = s.rows;
    var totals = aggregateRows(rows);
    var users = byUser(rows, payload.meta.calls_declared);
    /* Jumeau de FleetReport.total_calls. `totals.calls` agrège les lignes
     * modèle ; `totals.declared` reprend le compteur du résumé, que `byUser` a
     * déjà arbitré compte par compte — les deux ne coïncident pas, le résumé
     * comptant des appels qu'aucun modèle ne s'attribue. Les sections 1 et 5
     * retiennent le second, la section 7 ne peut ventiler que le premier. */
    totals.declared = 0;
    users.forEach(function (e) { totals.declared += e.calls; });
    var models = byModel(rows);
    /* La fenêtre effective d'une vue filtrée est l'intersection de la fenêtre
     * mesurée et du filtre de période : sélectionner août ne rend pas août
     * partiel, mais sélectionner « 30 derniers jours » rend partiels les deux
     * mois qu'elle chevauche. */
    var win = effectiveWindow(payload.meta, s.bounds);
    var trend = monthlyTrend(s.daily, s.sessions, win.from, win.to);
    return {
      state: state, meta: payload.meta, sub: s,
      empty: !rows.length && !s.daily.length && !s.sessions.length,
      totals: totals,
      users: Array.from(users.values()).sort(desc('total')),
      userMap: users,
      trend: trend,
      /* La dépense datable est celle du détail quotidien ; elle ne recouvre
       * pas le total des lignes modèle, et le rapport le dit déjà. */
      dated: sumBy(s.daily, 'cost'),
      rate: runRate(s.daily, payload.meta.run_rate_days, s.sessions, payload.meta),
      split: activitySplit(s.activity),
      eco: sessionEconomics(s.sessions, payload.meta.top_sessions),
      cache: cacheEconomics(rows),
      unit: modelUnitCosts(models),
      unpriced: rows.filter(function (r) { return !r.priced; }),
      harness: harnessView(payload, state)
    };
  }

  /* ══ Fabriques de balisage ══════════════════════════════════════════════ */

  /* `classes` donne, colonne par colonne, une classe optionnelle. La seule qui
   * compte vraiment est `prose` : les cellules sont en `nowrap` par défaut —
   * un montant coupé en deux lignes ne se lit pas — mais une colonne de phrases
   * doit revenir à la ligne, sinon le tableau déborde de la page. */
  function tableHtml(caption, headers, rows, classes) {
    if (!rows.length) return '';
    var cls = classes || [];
    var att = function (i) { return cls[i] ? ' class="' + cls[i] + '"' : ''; };
    var h = '<table>';
    if (caption) h += '<caption>' + caption + '</caption>';
    h += '<thead><tr>';
    headers.forEach(function (t, i) {
      h += '<th scope="col"' + att(i) + '>' + esc(t) + '</th>';
    });
    h += '</tr></thead><tbody>';
    rows.forEach(function (r) {
      h += '<tr>';
      r.forEach(function (c, i) {
        var nom = i === 0 ? 'th' : 'td';
        h += '<' + nom + (i === 0 ? ' scope="row"' : '') + att(i) + '>' + c + '</' + nom + '>';
      });
      h += '</tr>';
    });
    return h + '</tbody></table>';
  }

  function kpi(label, value, note, lead) {
    return '<div class="card kpi' + (lead ? ' lead' : '') + '">' +
      '<div class="label">' + esc(label) + '</div>' +
      '<div class="value">' + value + '</div>' +
      (note ? '<div class="note">' + note + '</div>' : '') + '</div>';
  }

  function vide(message) { return '<p class="empty">' + esc(message) + '</p>'; }

  function scopeBadge(view, sansPeriode, raison) {
    var parts = [];
    parts.push(view.sub.allUsers
      ? 'tous les comptes'
      : view.state.users.length + ' ' + pluriel(view.state.users.length, 'compte') + ' ' + pluriel(view.state.users.length, 'retenu'));
    if (sansPeriode) {
      parts.push(raison || 'la période ne s’applique pas à cette section');
    } else {
      parts.push(view.sub.bounds ? view.sub.bounds.label : 'toute la période');
    }
    return '<p class="scope' + (sansPeriode ? ' off' : '') + '">Périmètre : ' +
      esc(parts.join(' · ')) + '</p>';
  }

  /* Jumelle de `host_bucket_line()` côté Python. Les valeurs viennent du
   * payload, pas d'ici : le JavaScript écrit la phrase, il n'invente pas les
   * chiffres. Sans le bloc `host`, rien n'est rendu — une collecte antérieure
   * au correctif du collecteur ne porte pas ce compartiment, et une phrase à
   * trous vaut moins qu'une phrase absente. */
  /* Les entrées de `users` moins le compartiment du poste hôte, s'il existe.
   * Il porte de la dépense — elle reste donc dans les totaux — mais ce n'est
   * pas un compte : ni dans un dénombrement de comptes, ni dans une médiane
   * par compte. Le nom vient du payload ; sans bloc `host`, rien n'est filtré,
   * ce qui est le bon comportement sur une collecte antérieure au correctif. */
  function sansHote(users, meta) {
    var nom = meta && meta.host && meta.host.user;
    if (!nom) return users;
    return users.filter(function (e) { return e.user !== nom; });
  }

  function hostNote(meta) {
    var h = meta && meta.host;
    if (!h || !h.days || !h.from || !h.to) return '';
    return '<p class="note"><b>Activité non attribuée.</b> Le compartiment <code>' + esc(h.user) +
      '</code> porte ' + fmtUsd(h.cost) + ' sur ' + fmtInt(h.days) + ' ' +
      pluriel(h.days, 'journée') + ' d’activité, du <code>' + esc(h.from) +
      '</code> au <code>' + esc(h.to) + '</code> : c’est le poste sous lequel ' +
      'tourne la plateforme, et l’activité qu’il porte n’est imputable à ' +
      'aucun compte utilisateur. Elle entre dans les totaux de la collecte ' +
      '(section 10).</p>';
  }

  /* ══ Graphiques SVG ═════════════════════════════════════════════════════ */

  function tip(titre, lignes) {
    return ' data-tip="' + esc(titre + '\n' + lignes.join('\n')) + '"';
  }

  /* Largeur du `viewBox`, et pourquoi elle n'est pas décorative.
   *
   * Un SVG posé en `width: 100%` met tout à l'échelle, le texte compris : un
   * cadre de 900 unités rendu dans une carte de 520 px affiche ses libellés à
   * 6 px. La largeur du `viewBox` doit donc suivre celle du conteneur —
   * `LARGE` pour un graphique sur toute la largeur, `ETROIT` pour une carte de
   * grille `k2`. C'est le seul réglage qui garde le texte à sa taille. */
  var LARGE = 900, ETROIT = 500;

  /* Colonnes verticales. `hatch` marque la dernière barre d'un mois entamé. */
  function columns(items, opts) {
    if (!items.length) return '';
    var W = opts.width || LARGE, H = opts.height || 240, L = 64, R = 12, T = 14, B = 34;
    var iw = W - L - R, ih = H - T - B;
    var maxi = Math.max.apply(null, items.map(function (d) { return d.value; }));
    if (!(maxi > 0)) maxi = 1;
    var pas = iw / items.length, bw = Math.min(52, pas * 0.62);
    var s = '<svg class="chart" viewBox="0 0 ' + W + ' ' + H + '" role="img" aria-label="' +
      esc(opts.label || '') + '">';
    s += '<defs><pattern id="hatch" width="6" height="6" patternTransform="rotate(45)" patternUnits="userSpaceOnUse">' +
      '<rect width="6" height="6" fill="var(--series-1-soft)"/>' +
      '<line x1="0" y1="0" x2="0" y2="6" stroke="var(--series-1)" stroke-width="3"/></pattern></defs>';
    for (var g = 0; g <= 4; g++) {
      var y = T + ih - ih * g / 4;
      s += '<line class="gridline" x1="' + L + '" y1="' + y + '" x2="' + (W - R) + '" y2="' + y + '"/>';
      s += '<text x="' + (L - 8) + '" y="' + (y + 4) + '" text-anchor="end" class="muted">' +
        esc(opts.tick(maxi * g / 4)) + '</text>';
    }
    items.forEach(function (d, i) {
      var h = Math.max(d.value > 0 ? 2 : 0, ih * d.value / maxi);
      var x = L + pas * i + (pas - bw) / 2, y = T + ih - h;
      var fill = d.hatch ? 'url(#hatch)' : 'var(--series-1)';
      s += '<rect class="hit" x="' + (L + pas * i) + '" y="' + T + '" width="' + pas + '" height="' + ih + '"' +
        tip(d.label, d.tip || []) + '/>';
      s += '<rect class="mark" x="' + x + '" y="' + y + '" width="' + bw + '" height="' + h +
        '" rx="4" fill="' + fill + '"/>';
      s += '<text x="' + (x + bw / 2) + '" y="' + (H - 18) + '" text-anchor="middle">' + esc(d.short) + '</text>';
      if (d.top) s += '<text class="value" x="' + (x + bw / 2) + '" y="' + (y - 6) +
        '" text-anchor="middle">' + esc(d.top) + '</text>';
    });
    s += '<line class="axis" x1="' + L + '" y1="' + (T + ih) + '" x2="' + (W - R) + '" y2="' + (T + ih) + '"/>';
    return s + '</svg>';
  }

  /* Colonnes empilées à deux séries, 2 px de fond entre les segments. */
  function stacked(items, opts) {
    if (!items.length) return '';
    var W = opts.width || LARGE, H = 220, L = 64, R = 12, T = 14, B = 34;
    var iw = W - L - R, ih = H - T - B;
    var maxi = Math.max.apply(null, items.map(function (d) { return d.a + d.b; }));
    if (!(maxi > 0)) maxi = 1;
    var pas = iw / items.length, bw = Math.min(52, pas * 0.62);
    var s = '<svg class="chart" viewBox="0 0 ' + W + ' ' + H + '" role="img" aria-label="' +
      esc(opts.label || '') + '">';
    for (var g = 0; g <= 4; g++) {
      var y = T + ih - ih * g / 4;
      s += '<line class="gridline" x1="' + L + '" y1="' + y + '" x2="' + (W - R) + '" y2="' + y + '"/>';
      s += '<text x="' + (L - 8) + '" y="' + (y + 4) + '" text-anchor="end" class="muted">' +
        esc(fmtTokens(maxi * g / 4)) + '</text>';
    }
    items.forEach(function (d, i) {
      var ha = ih * d.a / maxi, hb = ih * d.b / maxi;
      var x = L + pas * i + (pas - bw) / 2;
      var yb = T + ih - hb, ya = yb - ha - (ha && hb ? 2 : 0);
      s += '<rect class="hit" x="' + (L + pas * i) + '" y="' + T + '" width="' + pas + '" height="' + ih + '"' +
        tip(d.label, d.tip || []) + '/>';
      if (hb > 0) s += '<rect class="mark s2" x="' + x + '" y="' + yb + '" width="' + bw + '" height="' + hb + '" rx="4"/>';
      if (ha > 0) s += '<rect class="mark s1" x="' + x + '" y="' + ya + '" width="' + bw + '" height="' + ha + '" rx="4"/>';
      s += '<text x="' + (x + bw / 2) + '" y="' + (H - 18) + '" text-anchor="middle">' + esc(d.short) + '</text>';
    });
    s += '<line class="axis" x1="' + L + '" y1="' + (T + ih) + '" x2="' + (W - R) + '" y2="' + (T + ih) + '"/>';
    return s + '</svg>';
  }

  /* Ligne sur une échelle bornée 0–100 %. Jamais superposée à une autre
   * grandeur : deux échelles sur un même cadre, c'est deux graphiques. */
  function pctLine(items, opts) {
    if (!items.length) return '';
    var W = opts.width || LARGE, H = 200, L = 52, R = 16, T = 14, B = 34;
    var iw = W - L - R, ih = H - T - B;
    var pas = items.length > 1 ? iw / (items.length - 1) : 0;
    var x0 = items.length > 1 ? L : L + iw / 2;
    var s = '<svg class="chart" viewBox="0 0 ' + W + ' ' + H + '" role="img" aria-label="' +
      esc(opts.label || '') + '">';
    for (var g = 0; g <= 4; g++) {
      var y = T + ih - ih * g / 4;
      s += '<line class="gridline" x1="' + L + '" y1="' + y + '" x2="' + (W - R) + '" y2="' + y + '"/>';
      s += '<text x="' + (L - 8) + '" y="' + (y + 4) + '" text-anchor="end" class="muted">' +
        esc(fmtPct(25 * g, 0)) + '</text>';
    }
    var pts = items.map(function (d, i) {
      return [x0 + pas * i, T + ih - ih * Math.max(0, Math.min(100, d.value)) / 100];
    });
    s += '<path class="' + (opts.serie || 's1') + '-line" d="M' +
      pts.map(function (p) { return p[0].toFixed(1) + ' ' + p[1].toFixed(1); }).join(' L') + '"/>';
    items.forEach(function (d, i) {
      s += '<circle class="mark ' + (opts.serie || 's1') + '" cx="' + pts[i][0] + '" cy="' + pts[i][1] + '" r="4.5"/>';
      s += '<rect class="hit" x="' + (pts[i][0] - pas / 2) + '" y="' + T + '" width="' + (pas || iw) + '" height="' + ih + '"' +
        tip(d.label, d.tip || []) + '/>';
      s += '<text x="' + pts[i][0] + '" y="' + (H - 18) + '" text-anchor="middle">' + esc(d.short) + '</text>';
    });
    if (items.length <= 14) {
      items.forEach(function (d, i) {
        s += '<text class="value" x="' + pts[i][0] + '" y="' + (pts[i][1] - 10) +
          '" text-anchor="middle">' + esc(fmtPct(d.value, 0)) + '</text>';
      });
    }
    s += '<line class="axis" x1="' + L + '" y1="' + (T + ih) + '" x2="' + (W - R) + '" y2="' + (T + ih) + '"/>';
    return s + '</svg>';
  }

  /* Barres horizontales triées — la forme qui laisse lire les libellés. */
  function bars(items, opts) {
    if (!items.length) return '';
    var W = opts.width || LARGE, L = opts.labelWidth || 200;
    var R = opts.valueWidth || 96, T = 6, bh = 22, gap = 8;
    var H = T * 2 + items.length * (bh + gap);
    var iw = W - L - R;
    var maxi = Math.max.apply(null, items.map(function (d) { return d.value; }));
    if (!(maxi > 0)) maxi = 1;
    var s = '<svg class="chart" viewBox="0 0 ' + W + ' ' + H + '" role="img" aria-label="' +
      esc(opts.label || '') + '">';
    items.forEach(function (d, i) {
      var y = T + i * (bh + gap), w = Math.max(d.value > 0 ? 2 : 0, iw * d.value / maxi);
      s += '<rect class="hit" x="0" y="' + y + '" width="' + W + '" height="' + bh + '"' +
        tip(d.label, d.tip || []) + '/>';
      s += '<text x="' + (L - 10) + '" y="' + (y + bh / 2 + 4) + '" text-anchor="end">' +
        esc(d.short || d.label) + '</text>';
      s += '<rect class="mark ' + (opts.serie || 's1') + '" x="' + L + '" y="' + y +
        '" width="' + w + '" height="' + bh + '" rx="4"/>';
      s += '<text class="value" x="' + (L + w + 8) + '" y="' + (y + bh / 2 + 4) + '">' + esc(d.top) + '</text>';
    });
    return s + '</svg>';
  }

  /* Histogramme des coûts de session, repères médiane et 9ᵉ décile. */
  function histogram(values, marks, opts) {
    if (!values.length) return '';
    var W = opts.width || LARGE, H = 240, L = 56, R = 16, T = 34, B = 40;
    var iw = W - L - R, ih = H - T - B;
    var maxi = Math.max.apply(null, values);
    if (!(maxi > 0)) maxi = 1;
    var n = Math.min(24, Math.max(6, Math.ceil(Math.sqrt(values.length))));
    var largeur = maxi / n, seaux = new Array(n).fill(0);
    values.forEach(function (v) {
      var i = Math.min(n - 1, Math.floor(v / largeur));
      seaux[i] += 1;
    });
    var haut = Math.max.apply(null, seaux) || 1;
    var pas = iw / n;
    var s = '<svg class="chart" viewBox="0 0 ' + W + ' ' + H + '" role="img" aria-label="' +
      esc(opts.label || '') + '">';
    for (var g = 0; g <= 4; g++) {
      var y = T + ih - ih * g / 4;
      s += '<line class="gridline" x1="' + L + '" y1="' + y + '" x2="' + (W - R) + '" y2="' + y + '"/>';
      s += '<text x="' + (L - 8) + '" y="' + (y + 4) + '" text-anchor="end" class="muted">' +
        esc(fmtInt(haut * g / 4)) + '</text>';
    }
    seaux.forEach(function (c, i) {
      var h = ih * c / haut, x = L + pas * i + 1, y = T + ih - h;
      s += '<rect class="hit" x="' + (L + pas * i) + '" y="' + T + '" width="' + pas + '" height="' + ih + '"' +
        tip(fmtUsd(largeur * i) + ' – ' + fmtUsd(largeur * (i + 1)),
          [fmtInt(c) + ' ' + pluriel(c, 'session')]) + '/>';
      if (h > 0) s += '<rect class="mark s1" x="' + x + '" y="' + y + '" width="' + Math.max(1, pas - 2) +
        '" height="' + h + '" rx="4"/>';
    });
    /* Sur une distribution à longue traîne, la médiane et le 9ᵉ décile tombent
     * tous deux près de l'origine : leurs étiquettes se chevauchent. On les
     * décale d'une ligne dès qu'elles sont trop proches, plutôt que de les
     * laisser s'écrire l'une sur l'autre — et on rentre celles qui touchent un
     * bord, sinon elles sortent du cadre. */
    var placees = [];
    marks.forEach(function (m) {
      if (m.value === null || !isFinite(m.value)) return;
      var x = L + iw * Math.min(1, m.value / maxi);
      var largeurTexte = 7 * String(m.label).length;
      var etage = 0;
      while (placees.some(function (p) {
        return p.etage === etage && Math.abs(p.x - x) < (p.demi + largeurTexte / 2 + 6);
      })) etage += 1;
      placees.push({ x: x, demi: largeurTexte / 2, etage: etage });
      var y = T - 10 - etage * 13;
      /* Rentrées dans l'aire de tracé, pas dans le cadre : à gauche s'étend la
       * gouttière des graduations, et une étiquette qui y déborde se lit
       * par-dessus un nombre. */
      var ancre = 'middle', tx = x;
      if (x - largeurTexte / 2 < L) { ancre = 'start'; tx = L; }
      else if (x + largeurTexte / 2 > W - R) { ancre = 'end'; tx = W - R; }
      /* Le trait part sous la pile d'étiquettes, pas sous la sienne : sinon
       * celui du repère du haut traverse le libellé du repère du bas. */
      s += '<line class="marker" x1="' + x + '" y1="' + (T - 4) + '" x2="' + x + '" y2="' + (T + ih) + '"/>';
      s += '<text class="muted" x="' + tx + '" y="' + y + '" text-anchor="' + ancre + '">' +
        esc(m.label) + '</text>';
    });
    s += '<line class="axis" x1="' + L + '" y1="' + (T + ih) + '" x2="' + (W - R) + '" y2="' + (T + ih) + '"/>';
    s += '<text x="' + L + '" y="' + (H - 10) + '">' + esc(fmtUsd(0)) + '</text>';
    s += '<text x="' + (W - R) + '" y="' + (H - 10) + '" text-anchor="end">' + esc(fmtUsd(maxi)) + '</text>';
    return s + '</svg>';
  }

  function figure(legende, svg, caption) {
    if (!svg) return '';
    return '<figure>' + (caption ? '<figcaption>' + caption + '</figcaption>' : '') +
      (legende || '') + svg + '</figure>';
  }

  function legend(entries) {
    if (entries.length < 2) return '';
    return '<p class="legend">' + entries.map(function (e) {
      return '<span><i class="' + e.cls + '"></i>' + esc(e.label) + '</span>';
    }).join('') + '</p>';
  }

  /* Le glossaire d'un tableau. Les couples viennent du payload, écrits une
   * seule fois côté Python : ce JavaScript ne rédige rien, il rend. C'est ce
   * qui fait tenir la concordance de prose avec le markdown sans surveillance.
   *
   * Replié par défaut — un lecteur qui connaît déjà les colonnes ne doit pas
   * scroller par-dessus dix définitions pour atteindre le tableau suivant. */
  function legendeBloc(v, cle) {
    var g = v.meta.legendes;
    var entrees = g && g.blocs ? g.blocs[cle] : null;
    if (!entrees || !entrees.length) return '';
    return '<details class="legende"><summary>' + esc(g.titre) + '</summary><ul>' +
      entrees.map(function (e) {
        /* e[1] est déjà échappé et balisé par `inline_html` côté Python. */
        return '<li><b>' + esc(e[0]) + '</b> — ' + e[1] + '</li>';
      }).join('') + '</ul></details>';
  }

  /* ══ Sections — jumelles des dix rendus de fleet_cost_report.py ═════════ */

  var S = {};

  S.s1 = function (v) {
    var m = v.meta, t = v.totals;
    var datePeriode = !!v.sub.bounds;
    /* Sous filtre de période, le total ne peut venir que du détail quotidien :
     * les lignes modèle ne portent pas de date. On le dit plutôt que de
     * laisser croire que c'est la même grandeur. */
    var total = datePeriode ? v.dated : t.fleet;
    var sessions = v.eco ? v.eco.count : 0;
    var appels = datePeriode ? sumBy(v.sub.daily, 'calls') : v.totals.declared;
    var tokens = datePeriode ? sumBy(v.sub.daily, 'tokens') : t.tokens;
    /* Jumeau du filtre Python : le compartiment du poste hôte porte de la
     * dépense, pas un compte. Le paragraphe juste en dessous dit qu'il n'est
     * imputable à aucun compte utilisateur ; le compter ici contredisait la phrase suivante. */
    var comptes = sansHote(v.users, m).length;

    var h = scopeBadge(v);
    if (v.empty) return h + vide('Aucune donnée sur ce périmètre.');

    var tuiles = [
      kpi(datePeriode ? 'Dépense datable sur la période' : 'Dépense cumulée sur la période',
        fmtUsd(total),
        datePeriode ? 'Reconstituée depuis le détail quotidien' : null, true)
    ];
    if (v.rate) {
      tuiles.push(kpi('Rythme actuel (' + m.run_rate_days + ' derniers jours)',
        fmtUsd(v.rate.monthly) + ' / mois',
        'Du ' + esc(jourMois(v.rate.since)) + ' au ' + esc(jourMois(v.rate.until, true))));
    }
    tuiles.push(kpi('Comptes actifs', fmtInt(comptes)));
    tuiles.push(kpi('Sessions', fmtInt(datePeriode ? sumBy(v.sub.daily, 'sessions') : declaredSessions(v))));
    tuiles.push(kpi('Appels API', fmtInt(appels)));
    tuiles.push(kpi('Volume traité', fmtTokens(tokens) + ' tokens'));
    var nbSessions = datePeriode ? sumBy(v.sub.daily, 'sessions') : declaredSessions(v);
    if (nbSessions) tuiles.push(kpi('Coût moyen par session', fmtUsd(total / nbSessions)));
    if (appels) tuiles.push(kpi('Coût moyen par appel API', fmtUsd(total / appels, 3)));

    /* Le compartiment du poste hôte, dit ici comme en première page du PDF.
     * Ses chiffres viennent du payload et ne bougent pas avec les filtres :
     * c'est ce qui ouvre la fenêtre mesurée, et un lecteur doit lire pourquoi
     * elle commence en février sans avoir à ouvrir l'annexe. */
    h += hostNote(m);

    h += '<div class="grid k4">' + tuiles.join('') + '</div>';
    h += legendeBloc(v, 's1-indicateurs');

    var constats = [];
    /* Deux mois **complets** seulement, comme le PDF : un mois que la fenêtre
     * ne couvre pas de bout en bout mesure sa troncature avant de mesurer
     * l’usage. Sur la collecte du 8 septembre, juin ne porte qu’une journée —
     * le comparer à août donnait ici un « ×645 » qui ne décrit rien, quand le
     * PDF annonçait ×21 de mois complet à mois complet. */
    /* La complétude ne suffit pas : depuis que la fenêtre remonte au poste
     * hôte, les premiers mois sont pleinement couverts mais ne portent que
     * quelques journées de pilote. Même socle qu’en Python — un mois qui pèse
     * moins que `escalation_base_min` du cumul ne sert pas de dénominateur. */
    var complets = v.trend.filter(function (x) { return x.cost > 0 && !x.partial; });
    var socle = total ? total * (m.escalation_base_min || 0) / 100 : 0;
    var bases = complets.filter(function (x) { return x.cost >= socle; });
    if (complets.length >= 2 && bases.length) {
      var pic = complets.reduce(function (a, b) { return b.cost > a.cost ? b : a; });
      var premier = bases[0];
      if (premier.cost > 0 && pic.cost > premier.cost) {
        var part = total ? pic.cost / total * 100 : 0;
        /* « sur la période », pas « en cours d’année » : la fenêtre est celle
         * que la collecte a mesurée, et elle ne couvre pas l’année. */
        constats.push('<b>L’usage a changé d’échelle sur la période.</b> Le mois ' +
          esc(deMois(pic.month)) + ' porte à lui seul ' + fmtUsd(pic.cost) + ', soit ' +
          fmtPct(part) + ' de la dépense cumulée, contre ' + fmtUsd(premier.cost) + ' en ' +
          esc(moisFr(premier.month)) + ' — un facteur ×' + fmtRatio(pic.cost / premier.cost) +
          ', de mois complet à mois complet. Le cumul décrit donc une montée en charge, ' +
          'pas un régime établi.');
      }
    }
    /* Le dénombrement et la médiane portent sur les comptes ; la part, sur le
     * total de la flotte — retirer le compartiment du dénominateur ferait dire
     * 86,2 % à une ligne que la colonne « Cumul » de la section 5 chiffre à
     * 83,2 %. Jumeau exact du filtre Python. */
    var couts = sansHote(v.users, m).map(function (e) { return e.total; })
      .sort(function (a, b) { return b - a; });
    if (couts.length >= 3) {
      var top2 = (couts[0] + couts[1]) / (total || 1) * 100;
      constats.push('<b>La dépense est très concentrée.</b> Deux comptes sur ' + fmtInt(couts.length) +
        ' portent ' + fmtPct(top2) + ' du total ; la dépense médiane par compte est de ' +
        fmtUsd(median(couts)) + '. Le pilotage d’un budget global se joue sur une poignée ' +
        'd’usages, pas sur la moyenne.');
    }
    if (v.cache && v.cache.saved > 0) {
      constats.push('<b>Le cache absorbe l’essentiel du volume.</b> ' + fmtPct(v.cache.share) +
        ' des tokens présentés en entrée sont servis depuis le cache, ce qui représente ' +
        fmtUsd(v.cache.saved) + ' d’économie sur la période — la dépense serait de ' +
        fmtUsd(t.fleet + v.cache.saved) + ' sans lui.');
    }
    /* Jumeau de _constat_harnais. La comparaison porte sur le mois précédent,
     * et le constat exige que le dernier mois domine tous les autres : opposer
     * le dernier au premier laissait un creux intermédiaire hors du récit, et
     * la première page racontait une montée régulière que le tableau de la
     * section 4 dément plus bas. Le seuil de base écarte les taux calculés sur
     * une poignée d’accès, où trois requêtes de moins valent des dizaines de
     * points. */
    var hb = v.harness;
    if (hb && hb.months.length >= 2) {
      var bases = hb.months.map(function (x) { return x.harnais + x.direct; });
      var taux = hb.months.map(function (x, i) {
        return bases[i] ? x.harnais / bases[i] * 100 : null;
      });
      var n = hb.months.length - 1;
      var domine = taux.every(function (t, i) {
        return t !== null && (i === n || taux[n] > t);
      });
      if (domine && bases[n] >= v.meta.bascule_base_min) {
        constats.push('<b>Le harnais devient l’accès normal au datalake.</b> ' +
          fmtPct(taux[n]) + ' des accès y passaient en ' + esc(moisFr(hb.months[n].month)) +
          ', contre ' + fmtPct(taux[n - 1]) + ' le mois précédent — et jamais autant ' +
          'sur les mois observés avant lui. L’accès SQL direct s’éteint au profit ' +
          'd’un chemin qui cadre, profile et capitalise ce qu’il découvre (section 4).');
      }
    }
    if (constats.length) {
      h += '<h3>Ce qu’il faut en retenir</h3><ul class="takeaways"><li>' +
        constats.join('</li><li>') + '</li></ul>';
    }
    return h;
  };

  function declaredSessions(v) {
    var n = 0, d = v.meta.sessions_declared || {};
    v.users.forEach(function (e) { n += d[e.user] || 0; });
    return n;
  }

  function jourMois(iso, avecAnnee) {
    var p = String(iso).split('-');
    return avecAnnee ? p[2] + '/' + p[1] + '/' + p[0] : p[2] + '/' + p[1];
  }

  S.s2 = function (v) {
    var h = scopeBadge(v);
    if (!v.trend.length) {
      return h + vide('Le détail quotidien n’est pas présent sur ce périmètre : ' +
        'la trajectoire ne peut pas être établie.');
    }
    var total = (v.sub.bounds ? v.dated : v.totals.fleet) || 1;
    /* Le socle de la section 1, appliqué au dénominateur de chaque ligne.
     * Le facteur de tête l'appliquait déjà, la colonne non — la première page
     * annonçait « ×18 » quand le tableau affichait « ×35 » sur une base de
     * 2,00 $, et un pilotage retient le plus gros des deux chiffres. */
    var socle = total * (v.meta.escalation_base_min || 0) / 100;
    var lignes = [], precedent = null, partiel = false, ecarte = false;
    v.trend.forEach(function (mois) {
      var variation = TIRET;
      /* Une variation suppose deux mois comparables — donc deux mois entiers.
       * Une base partielle disqualifie le rapport autant qu'un numérateur
       * partiel : juin 2026, une seule journée relevée, donnait un « ×44 » à
       * juillet qui ne mesurait que la troncature de sa propre base. */
      var entier = precedent !== null && precedent.cost > 0 &&
        !mois.partial && !precedent.partial;
      if (entier) {
        /* Le tableau saute les mois sans activité : mai 2026 est absent de la
         * collecte, et avril→juin se lisait comme une variation d'un mois sur
         * l'autre. Jumeau de `_mois_consecutifs`. */
        if (!moisConsecutifs(precedent.month, mois.month)) ecarte = true;
        else if (precedent.cost < socle) ecarte = true;
        else {
          var facteur = mois.cost / precedent.cost;
          if (facteur >= 3) variation = '×' + fmtRatio(facteur);
          else {
            var delta = (facteur - 1) * 100;
            variation = (delta >= 0 ? '+' : '') + fmtPct(delta);
          }
        }
      }
      precedent = mois;
      var libelle = moisFr(mois.month);
      if (mois.partial) { partiel = true; libelle += ' <em>(partiel)</em>'; }
      lignes.push([libelle, fmtUsd(mois.cost), fmtPct(mois.cost / total * 100), variation,
        fmtInt(mois.sessions), fmtInt(mois.calls), fmtTokens(mois.tokens)]);
    });

    var items = v.trend.map(function (mois) {
      return {
        value: mois.cost, hatch: mois.partial,
        short: mois.month.slice(5) + '/' + mois.month.slice(2, 4),
        label: moisFr(mois.month) + (mois.partial ? ' (partiel)' : ''),
        top: fmtUsd(mois.cost, 0),
        tip: [fmtUsd(mois.cost), fmtInt(mois.calls) + ' appels',
        fmtTokens(mois.tokens) + ' tokens', fmtInt(mois.days) + ' ' + pluriel(mois.days, 'jour')]
      };
    });
    h += '<p class="note">Volumes mesurés par le collecteur ; coût reconstitué au taux moyen du ' +
      'token de chaque compte (voir annexe).</p>';
    h += figure(partiel ? legend([{ cls: 's1', label: 'mois complet' }, { cls: 'partial', label: 'mois entamé' }]) : '',
      columns(items, { label: 'Dépense mensuelle', tick: function (x) { return fmtUsd(x, 0); } }),
      'Dépense par mois calendaire');
    h += '<div class="card">' + tableHtml('Détail mensuel',
      ['Mois', 'Coût', 'Part', 'Variation', 'Sessions', 'Appels', 'Tokens'], lignes) + '</div>';
    h += legendeBloc(v, 's2-trajectoire');

    var residu = (v.sub.bounds ? 0 : v.totals.fleet - sumBy(v.trend, 'cost'));
    if (residu > 0.01) {
      h += '<p class="note">Les parts ne totalisent pas 100 % : ' + fmtUsd(residu) +
        ' ne sont pas datables, faute d’être rapportés par compte dans le détail ' +
        'quotidien (voir section 5).</p>';
    }
    /* Les deux bouts de la fenêtre sont tronqués, pas seulement le dernier :
     * le premier mois ne commence qu'au jour où la mesure commence. Jumeau du
     * paragraphe de la section 2 du PDF. */
    var partiels = v.trend.filter(function (m) { return m.partial; });
    if (partiels.length) {
      var details = partiels.map(function (m) {
        return esc(moisFr(m.month)) + ' (' + fmtInt(m.days) + ' ' +
          pluriel(m.days, 'jour') + ' ' + pluriel(m.days, 'relevé') + ')';
      }).join(', ');
      var pl = partiels.length > 1;
      h += '<p class="note">' + (pl ? 'Deux mois sont tronqués' : 'Un mois est tronqué') +
        ' par les bornes de la mesure — ' + details + '. ' +
        (pl ? 'Leurs montants ne sont pas comparables' : 'Son montant n’est pas comparable') +
        ' à ceux des mois pleins ; aucune variation n’est calculée à partir ' +
        (pl ? 'd’eux' : 'de lui') + ', ni pour ' + (pl ? 'eux' : 'lui') + '.</p>';
    }
    /* Jumeau de la note `ecarte` du PDF : une colonne qui affiche « — » sans
     * dire pourquoi se lit comme une donnée manquante, alors que c'est un
     * refus de calculer. */
    if (ecarte) {
      h += '<p class="note">Une variation n’est affichée qu’entre deux mois ' +
        'entiers qui se suivent, et à condition que le mois de référence pèse ' +
        'au moins ' + fmtPct(v.meta.escalation_base_min || 0) + ' du cumul : ' +
        'en deçà, un facteur mesure la petitesse de son dénominateur plutôt ' +
        'qu’une montée en charge.</p>';
    }
    if (v.rate) {
      h += '<p class="note"><b>Rythme courant.</b> Sur les ' + v.meta.run_rate_days +
        ' derniers jours de la collecte (du ' + esc(jourMois(v.rate.since)) + ' au ' +
        esc(jourMois(v.rate.until, true)) + '), la flotte a dépensé ' + fmtUsd(v.rate.cost) +
        ' sur ' + fmtInt(v.rate.active_days) + ' ' +
        pluriel(v.rate.active_days, 'jour') + ' d’activité, pour ' +
        fmtInt(v.rate.sessions) + ' ' + pluriel(v.rate.sessions, 'session') +
        ' et ' + fmtInt(v.rate.users) + ' ' + pluriel(v.rate.users, 'compte') +
        ' ' + pluriel(v.rate.users, 'actif') + '. ' +
        'Reconduit tel quel : <b>' + fmtUsd(v.rate.monthly) + ' par mois</b>, soit de l’ordre de ' +
        ordreDeGrandeur(v.rate.monthly * 12) + ' sur douze mois.</p>' +
        /* Jumeau du PDF, seconde phrase comprise : sans elle, la note dit ce
         * que le chiffre n'est pas et jamais ce qu'on en fait. C'est pourtant
         * la phrase qui indique au lecteur comment provisionner, et dans quel
         * sens se tromper. */
        '<p class="note">C’est une reconduction, pas une prévision : elle suppose un usage ' +
        'stable, alors que la fenêtre retenue est précisément celle de la montée en charge. ' +
        'Elle donne l’ordre de grandeur à provisionner si le rythme actuel se maintient — ' +
        'au-dessus si l’adoption s’élargit à d’autres comptes, en dessous si l’activité ' +
        'retombe au niveau du premier semestre.</p>';
      h += rythmeRecent(v.rate, v.meta);
    }
    return h;
  };

  /* Jumeau de `_rythme_recent`. Une moyenne est muette sur sa propre pente :
   * reconduire trente jours dont les sept derniers valent le double, c'est
   * provisionner sur un chiffre que les données contredisent déjà. */
  function rythmeRecent(rate, meta) {
    if (!rate || !rate.monthly || !rate.recent_cost) return '';
    var ecart = (rate.recent_monthly - rate.monthly) / rate.monthly;
    if (Math.abs(ecart) < meta.recent_divergence) return '';
    var h = '<p class="note"><b>La moyenne masque une pente.</b> Les ' +
      meta.recent_days + ' derniers jours de la même fenêtre (du ' +
      esc(jourMois(rate.recent_since)) + ' au ' + esc(jourMois(rate.until)) +
      ') valent ' + fmtUsd(rate.recent_cost) + ', soit ' +
      fmtUsd(rate.recent_monthly) + ' ramenés à trente jours — ' +
      fmtPct(Math.abs(ecart) * 100) +
      (ecart > 0 ? ' de plus' : ' de moins') + ' que le rythme ci-dessus.';
    /* L'attribution ne se pose qu'à la hausse : savoir qui porte une poussée
     * change la provision, savoir qui a ralenti ne la change pas. */
    if (ecart > 0) {
      if (rate.recent_top_share >= meta.recent_concentration) {
        h += ' Cette semaine tient pour ' + fmtPct(rate.recent_top_share * 100) +
          ' au seul compte <code>' + esc(rate.recent_top_user) + '</code> : ' +
          'c’est la poussée d’un usage, pas encore un régime de flotte.';
      } else {
        h += ' Elle se répartit sur ' + fmtInt(rate.recent_users) + ' ' +
          pluriel(rate.recent_users, 'compte') + ', sans qu’un seul en porte la ' +
          'moitié : la pente est celle de la flotte, pas d’un usage.';
      }
    }
    return h + '</p>';
  }

  S.s3 = function (v) {
    var h = scopeBadge(v, true);
    if (!v.split.length) {
      return h + vide('La ventilation par nature d’activité n’est pas présente sur ce périmètre.');
    }
    var total = sumBy(v.split, 'cost') || 1;
    var retenus = v.split.slice(0, v.meta.top_activities);
    var reste = v.split.slice(v.meta.top_activities);
    var lignes = retenus.map(function (e) {
      return [esc(e.activity), fmtUsd(e.cost), fmtPct(e.cost / total * 100),
        fmtInt(e.turns), fmtInt(e.users.size)];
    });
    if (reste.length) {
      lignes.push(['Autres (' + reste.length + ' postes)', fmtUsd(sumBy(reste, 'cost')),
        fmtPct(sumBy(reste, 'cost') / total * 100), fmtInt(sumBy(reste, 'turns')), TIRET]);
    }
    h += '<p class="note">Nature du travail confié aux agents, telle que classée par le ' +
      'collecteur. Dépense répartie depuis le total revalorisé de chaque compte (voir annexe) : ' +
      'à lire comme un ordre de grandeur relatif.</p>';
    h += figure('', bars(retenus.map(function (e) {
      return {
        value: e.cost, short: e.activity, label: e.activity, top: fmtUsd(e.cost, 0),
        tip: [fmtUsd(e.cost), fmtPct(e.cost / total * 100) + ' de la dépense',
        fmtInt(e.turns) + ' tours', fmtInt(e.users.size) + ' ' + pluriel(e.users.size, 'compte')]
      };
    }), { label: 'Dépense par nature de travail' }), 'Postes de dépense, du plus lourd au plus léger');
    h += '<div class="card">' + tableHtml('Ventilation par poste',
      ['Poste', 'Dépense', 'Part', 'Tours', 'Comptes'], lignes) + '</div>';
    h += legendeBloc(v, 's3-activite');
    if (v.split.length >= 2) {
      var tete = v.split[0];
      h += '<p class="note"><b>' + esc(tete.activity) + '</b> est le premier poste avec ' +
        fmtPct(tete.cost / total * 100) + ' de la dépense ; les deux premiers postes en ' +
        'concentrent ' + fmtPct((v.split[0].cost + v.split[1].cost) / total * 100) + '.</p>';
    }
    return h;
  };

  S.s4 = function (v) {
    var hb = v.harness;
    var h = scopeBadge(v, true,
      'la période ne s’applique pas : les transcripts ne couvrent pas la fenêtre du collecteur');
    if (!hb) {
      return h + vide('Les transcripts de la plateforme n’ont pas pu être lus sur ce ' +
        'périmètre : l’usage du harnais n’est pas mesuré.');
    }
    h += '<p class="note">Data Explorer fournit un MCP unique pour la recherche, le profilage, ' +
      'les connaissances et le lignage. Les appels sont comparés aux accès directs reconnus ' +
      'dans les exports importés. La mesure vient des ' +
      'transcripts d’exécution — <b>noms d’outils seuls</b>, ni requêtes ni contenus.</p>';
    /* Jumeau du titre de la section 4 du PDF : « désormais » qualifie le
     * dernier mois, le cumul est nommé comme tel juste après. */
    var titre;
    if (hb.switchover === null) {
      titre = 'Aucun accès au datalake n’est relevé sur ce périmètre.';
    } else if (hb.last_rate !== null) {
      titre = '<b>' + fmtPct(hb.last_rate * 100) + ' des accès au datalake passent ' +
        'désormais par le harnais</b> — taux ' + esc(deMois(hb.last_month)) +
        (hb.partial ? ', mois en cours' : '') + '. Sur l’ensemble de la fenêtre ' +
        'mesurée, montée en charge comprise, la part cumulée est de ' +
        fmtPct(hb.switchover * 100) + '.';
    } else {
      titre = '<b>' + fmtPct(hb.switchover * 100) + ' des accès au datalake passent ' +
        'par le harnais</b> sur l’ensemble de la fenêtre mesurée.';
    }
    h += '<p class="note">Sur ' + fmtInt(hb.total) + ' ' +
      pluriel(hb.total, 'appel') + ' d’outils ' + pluriel(hb.total, 'relevé') +
      ', ' + fmtInt(hb.harness) + (hb.harness === 1 ? ' passe' : ' passent') +
      ' par le harnais et ' + fmtInt(hb.legacy) +
      ' par l’accès direct historique. ' + titre + '</p>';

    if (hb.months.length >= 2) {
      var dernier = hb.months[hb.months.length - 1].month;
      var items = hb.months.map(function (m) {
        var base = m.harnais + m.direct;
        var lib = moisFr(m.month) + (m.month === dernier && hb.partial ? ' (partiel)' : '');
        return {
          a: m.harnais, b: m.direct, value: base ? m.harnais / base * 100 : 0,
          short: m.month.slice(5) + '/' + m.month.slice(2, 4), label: lib,
          tip: [fmtInt(m.harnais) + ' appels harnais', fmtInt(m.direct) + ' accès direct',
            'bascule ' + (base ? fmtPct(m.harnais / base * 100) : TIRET)]
        };
      });
      h += '<h3>Bascule vers le harnais, mois par mois</h3>';
      h += '<div class="grid k2">' +
        '<div class="card"><h4>Volumes d’appels</h4>' +
        figure(legend([{ cls: 's1', label: 'harnais' }, { cls: 's2', label: 'accès direct' }]),
          stacked(items, { label: 'Appels harnais et accès direct par mois', width: ETROIT })) + '</div>' +
        '<div class="card"><h4>Taux de bascule</h4>' +
        figure('', pctLine(items, { label: 'Part des accès passant par le harnais', width: ETROIT })) + '</div>' +
        '</div>';
      h += '<div class="card">' + tableHtml('Bascule mensuelle',
        ['Mois', 'Appels harnais', 'Accès direct', 'Taux de bascule'],
        hb.months.map(function (m) {
          var base = m.harnais + m.direct;
          return [esc(moisFr(m.month) + (m.month === dernier && hb.partial ? ' (partiel)' : '')),
            fmtInt(m.harnais), fmtInt(m.direct), base ? fmtPct(m.harnais / base * 100) : TIRET];
        })) + '</div>';
      h += legendeBloc(v, 's4-bascule');
      var p = hb.months[0], d = hb.months[hb.months.length - 1];
      var bp = p.harnais + p.direct, bd = d.harnais + d.direct;
      if (bp && bd) {
        var tauxP = p.harnais / bp * 100, tauxD = d.harnais / bd * 100;
        var note = 'La bascule est passée de ' + fmtPct(tauxP) + ' en ' + esc(moisFr(p.month)) +
          ' à ' + fmtPct(tauxD) + ' en ' + esc(moisFr(d.month)) + '.';
        /* Jumeau de la section 4 du PDF. Une série non monotone résumée par
         * ses deux bouts est une demi-vérité : le creux se lit dans le tableau
         * juste au-dessus, autant le nommer avant que le lecteur l'y trouve. */
        var creux = null;
        hb.months.slice(1, -1).forEach(function (m) {
          var b = m.harnais + m.direct;
          if (!b) return;
          var t = m.harnais / b * 100;
          if (creux === null || t < creux.taux) creux = { taux: t, month: m.month };
        });
        if (creux !== null && creux.taux < Math.min(tauxP, tauxD)) {
          note += ' Le trajet n’est pas linéaire : il redescend à ' + fmtPct(creux.taux) +
            ' ' + esc(deMois(creux.month)) + ', quand l’élargissement à de nouveaux comptes ' +
            'a précédé leur passage au harnais.';
        }
        if (bp < v.meta.switchover_min_calls * 10) {
          note += ' Le point de départ repose sur ' + fmtInt(bp) + ' accès seulement : ' +
            'il situe un ordre de grandeur, pas un régime.';
        }
        if (hb.partial) {
          note += ' Le dernier mois s’arrête au jour de la collecte : c’est le ' +
            'taux qui se lit, pas le volume.';
        }
        h += '<p class="note">' + note + '</p>';

        /* Jumeau de `_comptes_bascules`. La première objection à un taux qui
         * bondit, c'est qu'il puisse ne mesurer qu'un silence : si le gros
         * consommateur d'accès direct cesse de travailler, la part du harnais
         * monte sans que personne n'ait basculé. Compter les comptes qui ont
         * changé de chemin distingue une adoption d'un artefact de
         * dénominateur — et sous filtre, le compte se refait sur la sélection. */
        var prec = hb.months[hb.months.length - 2].month, bascules = 0;
        hb.accounts.forEach(function (a) {
          var av = a.monthly[prec] || {}, ap = a.monthly[d.month] || {};
          var ha = av.harnais || 0, da = av.postgres_direct || 0;
          var hp = ap.harnais || 0, dp = ap.postgres_direct || 0;
          if (ha + da < v.meta.switchover_min_calls) return;
          if (da > ha && hp > dp) bascules += 1;
        });
        if (bascules) {
          h += '<p class="note">' + (bascules === 1
            ? 'Un compte qui accédait encore en direct en ' + esc(moisFr(prec)) + ' passe'
            : fmtInt(bascules) + ' comptes qui accédaient encore en direct en ' +
              esc(moisFr(prec)) + ' passent') +
            ' par le harnais en ' + esc(moisFr(d.month)) + ' : l’accès direct ' +
            's’éteint parce que des comptes changent de chemin, non parce que ' +
            'leur activité cesse.</p>';
        }
      }
    }

    var actifs = hb.accounts.filter(function (a) { return a.harness || a.legacy; });
    if (actifs.length) {
      h += '<h3>Par compte</h3><div class="card">' + tableHtml('Usage du harnais par compte',
        ['Compte', 'Harnais', 'Accès direct', 'Bascule', 'Outils distincts',
          'Workflow conforme', 'Capitalisation'],
        actifs.map(function (a) {
          var base = a.harness + a.legacy;
          return ['<code>' + esc(a.user) + '</code>', fmtInt(a.harness), fmtInt(a.legacy),
            (base >= v.meta.switchover_min_calls && base) ? fmtPct(a.harness / base * 100) : TIRET,
            a.harness ? fmtInt(a.depth) : TIRET,
            a.sql_sessions ? fmtPct(a.compliant_sessions / a.sql_sessions * 100) : TIRET,
            fmtInt(a.capitalisation)];
        })) + '</div>';
      h += legendeBloc(v, 's4-comptes');
      /* Le tableau est plus court que celui de la section 5, et un lecteur qui
       * compte les lignes le remarque. Sous filtre, l'écart se referme souvent
       * de lui-même : la phrase ne sort que s'il reste quelque chose à dire. */
      var muets = hb.accounts.length - actifs.length;
      if (muets > 0) {
        h += '<p class="note">' + (muets === 1
          ? 'Un compte couvert par les transcripts n’apparaît pas ici : il a travaillé'
          : fmtInt(muets) + ' comptes couverts par les transcripts n’apparaissent ' +
            'pas ici : ils ont travaillé') +
          ' sans jamais accéder au datalake, ni par le harnais ni en direct.</p>';
      }
    }

    if (hb.families.length) {
      var tf = sumBy(hb.families, 'calls') || 1;
      var top = hb.families.slice(0, v.meta.top_harness_tools);
      h += '<h3>À quoi le harnais sert</h3>';
      h += figure('', bars(top.map(function (f) {
        return {
          value: f.calls, short: f.name, label: f.name, top: fmtInt(f.calls),
          tip: [fmtInt(f.calls) + ' appels', fmtPct(f.calls / tf * 100) + ' des appels harnais']
        };
      }), { label: 'Appels par famille d’outils' }), 'Familles d’outils les plus sollicitées');
      h += '<div class="card">' + tableHtml('Familles d’outils',
        ['Famille d’outils', 'Appels', 'Part'],
        top.map(function (f) { return [esc(f.name), fmtInt(f.calls), fmtPct(f.calls / tf * 100)]; })) + '</div>';
      h += legendeBloc(v, 's4-familles');
    }

    var phrases = [fmtInt(hb.depth) + ' outils distincts du harnais sont employés sur ce périmètre, par ' +
      fmtInt(hb.users_with_harness) + ' ' + pluriel(hb.users_with_harness, 'compte') + '.'];
    /* Accords au singulier compris, comme le PDF. C'est ici que le filtrage du
     * dashboard mord le plus : un compte qui n'a versé qu'une annotation, ou
     * n'a tenu qu'une session SQL, lisait « 1 appel ont enrichi » et
     * « Sur 1 sessions ». */
    var tetes = hb.tools.slice(0, 3);
    if (tetes.length) {
      phrases.push((tetes.length === 1 ? 'Le plus sollicité est ' : 'Les plus sollicités sont ') +
        tetes.map(function (t) {
          return '<code>' + esc(t.name) + '</code> (' + fmtInt(t.calls) + ')';
        }).join(', ') + '.');
    }
    if (hb.compliance !== null) {
      phrases.push('Sur ' + fmtInt(hb.sql_sessions) + ' ' +
        pluriel(hb.sql_sessions, 'session') + ' ayant exécuté du SQL, ' +
        fmtPct(hb.compliance * 100) +
        ' ont cadré et profilé avant leur première requête.');
    }
    if (hb.harness) {
      phrases.push(fmtPct(hb.batch_share * 100) + ' des appels sont groupés ' +
        '(<code>*_batch</code>), ce qui réduit d’autant les allers-retours facturés.');
    }
    if (!hb.capitalisation) {
      /* Le cas courant dès qu'on filtre sur un compte. Vanter au passé un
       * savoir « disponible pour toutes les sessions suivantes » quand rien
       * n'a été versé, c'est promettre un acquis qui n'existe pas. */
      phrases.push('Aucun appel n’a enrichi le catalogue de jointures ni les ' +
        'annotations métier.');
    } else {
      phrases.push(fmtInt(hb.capitalisation) + ' ' + pluriel(hb.capitalisation, 'appel') +
        (hb.capitalisation === 1 ? ' a enrichi' : ' ont enrichi') +
        ' le catalogue de jointures ou les annotations métier — un savoir acquis ' +
        'une fois, disponible pour toutes les sessions suivantes.');
    }
    h += '<h3>Maturité d’usage</h3><p class="note">' + phrases.join(' ') + '</p>';
    return h;
  };

  S.s5 = function (v) {
    var h = scopeBadge(v, true);
    if (!v.users.length) return h + vide('Aucun compte sur ce périmètre.');
    var total = v.totals.fleet;
    var declarees = v.meta.sessions_declared || {};
    var cumul = 0, lignes = [], cumules = [];
    v.users.forEach(function (e) {
      var part = total ? e.total / total * 100 : 0;
      cumul += part;
      cumules.push({ user: e.user, value: cumul });
      var n = declarees[e.user] || 0;
      lignes.push(['<code>' + esc(e.user) + '</code>', fmtUsd(e.total), fmtPct(part),
        fmtPct(cumul), fmtInt(n), n ? fmtUsd(e.total / n) : TIRET,
        fmtInt(e.calls), fmtTokens(e.tokens)]);
    });
    h += '<p class="note">Dépense revalorisée à la grille du référentiel, triée par montant ' +
      'décroissant. La colonne cumulée situe chaque compte dans la distribution.</p>';
    h += '<div class="grid k2">' +
      '<div class="card"><h4>Dépense par compte</h4>' + figure('', bars(v.users.map(function (e) {
        return {
          value: e.total, short: e.user, label: e.user, top: fmtUsd(e.total, 0),
          tip: [fmtUsd(e.total), fmtInt(e.calls) + ' appels', fmtTokens(e.tokens) + ' tokens']
        };
      }), { label: 'Dépense par compte', width: ETROIT, labelWidth: 84, valueWidth: 76 })) + '</div>' +
      '<div class="card"><h4>Part cumulée</h4>' + figure('', pctLine(cumules.map(function (c, i) {
        return {
          value: c.value, short: String(i + 1), label: c.user,
          tip: ['cumul ' + fmtPct(c.value) + ' au rang ' + (i + 1)]
        };
      }), { label: 'Part cumulée de la dépense', serie: 's2', width: ETROIT })) + '</div>' +
      '</div>';
    h += '<div class="card">' + tableHtml('Consommation par compte',
      ['Compte', 'Dépense', 'Part', 'Cumul', 'Sessions', '$/session', 'Appels', 'Tokens'],
      lignes) + '</div>';
    h += legendeBloc(v, 's5-comptes');
    if (v.meta.collapsed_models.length) {
      /* Accord au singulier compris, comme le PDF : la collecte réelle replie
       * quatre modèles Gemini, mais un périmètre n'en repliant qu'un écrivait
       * « 1 modèle … ne sont pas rapportés … ils sont comptés ». */
      var nRepliés = v.meta.collapsed_models.length;
      var unSeul = nRepliés === 1;
      h += '<p class="note">' + fmtInt(nRepliés) + ' ' +
        pluriel(nRepliés, 'modèle') + ' (' +
        v.meta.collapsed_models.map(function (m) { return '<code>' + esc(m) + '</code>'; }).join(', ') +
        ') ' + (unSeul ? 'n’est pas rapporté' : 'ne sont pas rapportés') +
        ' par compte par le collecteur ; ' +
        (unSeul ? 'il est compté' : 'ils sont comptés') + ' une fois dans le ' +
        'total de la section 1' + (v.sub.allUsers ? ', pour ' + fmtUsd(v.totals.borrowed) : '') +
        ', mais ' + (unSeul ? 'n’apparaît' : 'n’apparaissent') + ' pas dans ce tableau.' +
        (v.sub.allUsers ? '' : ' Une sélection de comptes étant active, ' +
          (unSeul ? 'il est également exclu' : 'ils sont également exclus') +
          ' du total affiché : le collecteur ne sait pas à qui ' +
          (unSeul ? 'l’' : 'les ') + 'imputer.') + '</p>';
    }
    /* Le tableau compte une ligne de plus que la section 1 ne compte de comptes.
     * L'écart est voulu — la dépense du compartiment est réelle et doit figurer
     * quelque part — mais il se lit comme une erreur tant que la ligne n'est pas
     * nommée pour ce qu'elle est. Jumeau du PDF. */
    var hote = v.meta.host && v.meta.host.user;
    if (hote && v.users.some(function (e) { return e.user === hote; })) {
      h += '<p class="note"><code>' + esc(hote) + '</code> n’est pas un compte : ' +
        'c’est le poste sous lequel tourne la plateforme, et son activité n’est ' +
        'imputable à aucun compte utilisateur (section 10). Elle figure ici parce qu’elle est ' +
        'réelle, et elle explique que ce tableau porte une ligne de plus que la ' +
        'section 1 ne compte de comptes.</p>';
    }
    return h;
  };

  S.s6 = function (v) {
    var h = scopeBadge(v);
    var e = v.eco;
    if (!e) return h + vide('Le détail par session n’est pas présent sur ce périmètre.');
    h += '<p class="note">Dépense de chaque compte répartie sur ses sessions au prorata des ' +
      'appels API (voir annexe). Ce qui compte ici est la forme de la distribution, pas le ' +
      'montant exact d’une session donnée.</p>';
    h += '<div class="grid k4">' +
      kpi('Sessions analysées', fmtInt(e.count)) +
      kpi('Coût médian', fmtUsd(e.median)) +
      kpi('9ᵉ décile', fmtUsd(e.p90), e.count < 10 ? 'Moins de 10 sessions : le maximum est retenu' : null) +
      kpi('Session la plus lourde', fmtUsd(e.max)) +
      '</div>';
    h += figure('', histogram(e.values, [
      { value: e.median, label: 'médiane' },
      { value: e.p90, label: '9ᵉ décile' }
    ], { label: 'Distribution du coût des sessions' }),
      'Distribution du coût réparti des sessions');
    h += '<div class="card">' + tableHtml('Indicateurs de distribution', ['Indicateur', 'Valeur'], [
      ['Sessions analysées', fmtInt(e.count)],
      ['Coût médian d’une session', fmtUsd(e.median)],
      ['Coût moyen d’une session', e.mean_text],
      ['9ᵉ décile', fmtUsd(e.p90)],
      ['Session la plus lourde', fmtUsd(e.max)],
      ['Part des 10 sessions les plus lourdes', fmtPct(e.top10_share)],
      ['Part des 25 sessions les plus lourdes', fmtPct(e.top25_share)]
    ]) + '</div>';
    h += '<p class="note"><b>Une poignée de sessions fait le budget.</b> ' + fmtPct(e.top10_share) +
      ' de la dépense tient dans 10 sessions sur ' + fmtInt(e.count) + '. Un examen de ces ' +
      'sessions — ce qu’elles cherchaient à produire, si elles ont abouti — rapporte ' +
      'davantage qu’une consigne générale de sobriété adressée à toute la flotte.</p>';
    h += '<div class="card">' + tableHtml('Sessions les plus lourdes',
      ['#', 'Compte', 'Coût réparti', 'Appels', 'Tours', 'Date'],
      e.top.map(function (s, i) {
        return [fmtInt(i + 1), '<code>' + esc(s.u) + '</code>', fmtUsd(s.cost),
          fmtInt(s.calls), fmtInt(s.turns), esc(s.d || TIRET)];
      })) + '</div>';
    h += legendeBloc(v, 's6-distribution');
    return h;
  };

  S.s7 = function (v) {
    var h = scopeBadge(v, true);
    var total = v.totals.internal || 1;
    if (v.unit.length) {
      h += '<p class="note">Le <code>$/Mtok</code> est le coût <b>observé</b> au million de ' +
        'tokens : il intègre le mix réel entre entrée, sortie et cache de chaque modèle, et ' +
        'n’est donc pas son tarif catalogue.</p>';
      h += figure('', bars(v.unit.map(function (e) {
        return {
          value: e.per_mtok, short: e.model, label: e.model, top: fmtUsd(e.per_mtok),
          tip: [fmtUsd(e.per_mtok) + ' au million de tokens', fmtUsd(e.cost) + ' de dépense',
          fmtTokens(e.tokens) + ' tokens']
        };
      }), { label: 'Coût observé au million de tokens' }), 'Coût observé au million de tokens');
      h += '<div class="card">' + tableHtml('Dépense et coût unitaire par modèle',
        ['Modèle', 'Dépense', 'Part', 'Appels', 'Tokens', '$/Mtok', 'Comptes'],
        v.unit.map(function (e) {
          return ['<code>' + esc(e.model) + '</code>', fmtUsd(e.cost),
            fmtPct(e.cost / total * 100), fmtInt(e.calls), fmtTokens(e.tokens),
            fmtUsd(e.per_mtok),
            v.meta.collapsed_models.indexOf(e.model) >= 0 ? 'non attribué' : fmtInt(e.users.size)];
        })) + '</div>';
      h += legendeBloc(v, 's7-modeles');
      var tete = v.unit[0];
      var moinsCher = v.unit.reduce(function (a, b) { return b.per_mtok < a.per_mtok ? b : a; });
      if (moinsCher.model !== tete.model && moinsCher.per_mtok > 0) {
        h += '<p class="note"><b>Le mix de modèles est le premier déterminant du coût.</b> ' +
          '<code>' + esc(tete.model) + '</code> porte ' + fmtPct(tete.cost / total * 100) +
          ' de la dépense à ' + fmtUsd(tete.per_mtok) + ' le million de tokens, quand <code>' +
          esc(moinsCher.model) + '</code> revient à ' + fmtUsd(moinsCher.per_mtok) +
          ' — un rapport de ' + fmtRatio(tete.per_mtok / moinsCher.per_mtok) +
          '. Tout report de charge d’un modèle vers l’autre se lit dans cet écart, à ' +
          'condition que la tâche s’y prête : sur les travaux où le modèle le plus capable ' +
          'évite une reprise, il reste le moins cher des deux.</p>';
      }
    } else {
      h += vide('Aucun modèle valorisé sur ce périmètre.');
    }

    if (v.cache) {
      h += '<h3>Effet du cache</h3>';
      h += '<div class="grid k3">' +
        kpi('Part du volume servie par le cache', fmtPct(v.cache.share)) +
        kpi('Économie réalisée', fmtUsd(v.cache.saved), null, true) +
        kpi('Tokens servis depuis le cache', fmtTokens(v.cache.cache_read)) +
        '</div>';
      h += '<div class="card">' + tableHtml('Effet du cache', ['Indicateur', 'Valeur'], [
        ['Tokens servis depuis le cache', fmtTokens(v.cache.cache_read)],
        ['Tokens d’entrée facturés plein tarif', fmtTokens(v.cache.input)],
        ['Tokens d’écriture de cache', fmtTokens(v.cache.cache_write)],
        ['Part du volume servie par le cache', fmtPct(v.cache.share)],
        ['<b>Économie réalisée</b>', '<b>' + fmtUsd(v.cache.saved) + '</b>']
      ]) + '</div>';
      h += legendeBloc(v, 's7-cache');
      h += '<p class="note">À volume identique sans cache, la dépense aurait été de ' +
        fmtUsd(v.totals.fleet + v.cache.saved) + ' au lieu de ' + fmtUsd(v.totals.fleet) +
        '. C’est un acquis de la façon dont les sessions sont conduites, pas un effet de ' +
        'tarif : il se perd si les contextes cessent d’être réutilisés.</p>';
    }

    if (v.unpriced.length) {
      var modeles = Array.from(new Set(v.unpriced.map(function (r) { return r.key || r.label; }))).sort();
      /* Le tableau ci-dessus ne porte que les modèles valorisés : un lecteur qui
       * additionne ses appels y trouve moins que le total de la section 1. Dire
       * ce que portent les lignes absentes rend les deux réconciliables sans
       * ouvrir la collecte. Jumeau du PDF. */
      var appelsHg = sumBy(v.unpriced, 'calls');
      var tokensHg = sumBy(v.unpriced, 'total_tokens');
      h += '<p class="note">' + fmtInt(modeles.length) + ' ' + pluriel(modeles.length, 'modèle') +
        ' hors grille interne (' + modeles.map(function (m) {
          return '<code>' + esc(m) + '</code>';
        }).join(', ') + ') pèsent ' + fmtUsd(v.totals.borrowed) + ', soit ' +
        fmtPct(v.totals.borrowed / (v.totals.fleet || 1) * 100) + ' du total ; leur coût est ' +
        'repris du chiffrage externe, jamais compté à zéro. Ils portent ' +
        fmtInt(appelsHg) + ' ' + pluriel(appelsHg, 'appel') + ' et ' +
        fmtTokens(tokensHg) + ' tokens, absents du tableau ci-dessus : ses ' +
        'colonnes ne totalisent donc pas les volumes de la section 1.</p>';
    }
    return h;
  };

  S.s8 = function (v) {
    var h = scopeBadge(v, true);
    var leviers = [], total = v.totals.fleet || 1, e = v.eco;
    if (e && e.top10_share > 20) {
      leviers.push(['Examiner les sessions les plus lourdes',
        fmtPct(e.top10_share) + ' de la dépense',
        '10 sessions sur ' + fmtInt(e.count) + ' concentrent ' +
        fmtUsd(e.total * e.top10_share / 100) + '. Comprendre ce qu’elles produisaient est ' +
        'le geste au meilleur rendement.']);
    }
    if (v.unit.length >= 2) {
      var tete = v.unit[0];
      var moinsCher = v.unit.reduce(function (a, b) { return b.per_mtok < a.per_mtok ? b : a; });
      if (moinsCher.model !== tete.model && moinsCher.per_mtok > 0) {
        var gain = tete.cost * 0.10 * (1 - moinsCher.per_mtok / tete.per_mtok);
        leviers.push(['Arbitrer le mix de modèles',
          '≈ ' + fmtUsd(gain) + ' pour 10 % de charge reportée',
          '<code>' + esc(tete.model) + '</code> coûte ' +
          fmtRatio(tete.per_mtok / moinsCher.per_mtok) + ' fois <code>' + esc(moinsCher.model) +
          '</code> au million de tokens. À réserver aux tâches où la différence de résultat le justifie.']);
      }
    }
    if (v.cache && v.cache.saved > 0) {
      leviers.push(['Préserver la réutilisation du contexte',
        fmtUsd(v.cache.saved) + ' déjà acquis',
        fmtPct(v.cache.share) + ' du volume passe par le cache. C’est un gain à défendre, ' +
        'pas à conquérir : il disparaît si les sessions se fragmentent.']);
    }
    if (v.unpriced.length) {
      leviers.push(['Compléter la grille tarifaire',
        fmtUsd(v.totals.borrowed) + ' non vérifiables',
        'Les modèles hors grille sont chiffrés par une source tierce. Renseigner leur tarif ' +
        '(<code>cost_set_price</code>) referme cet angle mort.']);
    }
    if (v.rate && v.rate.monthly > 0) {
      leviers.push(['Cadrer le budget sur le rythme, pas sur le cumul',
        fmtUsd(v.rate.monthly) + ' / mois observés',
        /* La fenêtre nommée est celle de la mesure, pas celle du filtre : cette
         * section ignore le filtre de période, et un cumul sans fenêtre ne dit
         * pas sur combien de temps il s’est constitué. */
        'Le cumul de ' + fmtUsd(total) + ' sur la fenêtre mesurée (' + esc(v.meta.period) +
        ') décrit une montée en charge, pas un régime établi. ' +
        'Le rythme des ' + v.meta.run_rate_days + ' derniers jours est la base de projection pertinente.']);
    }
    if (!leviers.length) return h + vide('Aucun levier significatif ne se dégage de ce périmètre.');
    h += '<p class="note">Chaque levier est adossé à un chiffre du rapport. Les montants ' +
      'indiqués sont des ordres de grandeur destinés à hiérarchiser, pas des économies engagées.</p>';
    h += '<div class="card">' + tableHtml('Leviers d’action',
      ['Levier', 'Enjeu', 'Fondement'],
      leviers.map(function (l) { return [esc(l[0]), esc(l[1]), l[2]]; }),
      ['prose', '', 'prose']) + '</div>';
    h += legendeBloc(v, 's8-leviers');
    return h;
  };

  S.s9 = function (v) {
    var r = v.meta.rse;
    var h = scopeBadge(v, true, 'le volet environnemental ne dépend pas du périmètre');
    if (r.error) return h + vide('Référentiel environnemental illisible : ' + r.error);
    if (!r.factors.length && !r.zones.length) {
      return h + '<p class="note">Le référentiel environnemental est <b>vide</b> : aucun facteur ' +
        'énergétique par modèle, aucune intensité carbone par zone. Aucune empreinte n’est ' +
        'donc chiffrée dans ce rapport.</p><p class="note">Le référentiel refuse un facteur sans ' +
        'source publiée. Pour ouvrir ce volet, il faut verser des sources recevables via ' +
        '<code>cost_set_rse_factor</code> (Wh/Mtok par modèle) et ' +
        '<code>cost_set_carbon_intensity</code> (gCO2e/kWh par zone d’hébergement) — ' +
        'l’écriture au référentiel partagé requiert un accord explicite.</p>';
    }
    if (r.factors.length) {
      h += '<div class="card">' + tableHtml('Facteurs énergétiques par modèle',
        ['Modèle', 'Wh/Mtok entrée', 'Wh/Mtok sortie', 'Source', 'Confiance'],
        r.factors.map(function (f) {
          return ['<code>' + esc(f.model) + '</code>', esc(f.wh_in), esc(f.wh_out),
            esc(f.source), esc(f.confidence)];
        })) + '</div>';
    }
    if (r.zones.length) {
      h += '<div class="card">' + tableHtml('Intensité carbone par zone',
        ['Zone', 'gCO2e/kWh', 'Source'],
        r.zones.map(function (z) { return [esc(z.zone), esc(z.gco2e), esc(z.source)]; })) + '</div>';
    }
    return h;
  };

  S.s10 = function (v) {
    var m = v.meta, t = v.totals;
    var h = scopeBadge(v, true, 'la méthode ne dépend pas du périmètre');
    h += '<h3>Comment les montants sont obtenus</h3>';
    h += '<p class="note">La dépense n’est pas reprise du chiffrage du collecteur : elle est ' +
      '<b>recalculée à partir des tokens</b>, modèle par modèle, avec la grille tarifaire du ' +
      'référentiel. Le collecteur chiffre en effet à 0 $ les modèles qu’il ne connaît pas, ' +
      'tout en reportant fidèlement leurs tokens — un zéro qui se lit comme une mesure.</p>';
    h += '<p class="note">Ce dashboard n’applique aucun tarif : il additionne les montants ' +
      'déjà revalorisés, enregistrement par enregistrement. Filtrer sélectionne un ' +
      'sous-ensemble et le somme — à l’état « tous comptes, toute la période », chaque ' +
      'chiffre retombe sur celui du PDF.</p>';
    h += '<div class="card">' + tableHtml('Chaîne de production', ['Étape', 'Source'], [
      ['Collecte', '<code>collect-codeburn.sh</code>, tous les comptes de la plateforme'],
      ['Fichiers lus', '<code>' + esc(m.csv_dir_name) + '/</code> (répertoire de collecte partagé)'],
      ['Grille tarifaire', esc(m.pricing_rows) + ' tarifs — ' + esc(m.pricing_source)],
      ['Revalorisation', '<code>scripts/fleet_cost_report.py</code>'],
      ['Rendu du dashboard', '<code>scripts/fleet_dashboard.py</code>']
    ], ['', 'prose']) + '</div>';

    h += '<h3>Contrôle de fiabilité de la grille</h3>';
    if (t.gap_pct === null) {
      h += '<p class="note">Aucun modèle n’est valorisé des deux côtés sur ce périmètre : le ' +
        'contrôle croisé n’a pas pu être effectué.</p>';
    } else if (t.gap_pct < m.reconciliation_tolerance) {
      h += '<p class="note">Sur les modèles que les deux chaînes savent valoriser, la grille ' +
        'interne donne ' + fmtUsd(t.common_internal) + ' et le chiffrage externe ' +
        fmtUsd(t.common_codeburn) + ' — un écart de ' +
        fmtUsd(Math.abs(t.common_internal - t.common_codeburn)) + '. Deux calculs indépendants ' +
        'qui convergent à ce niveau valident les tarifs employés, et donc la revalorisation ' +
        'appliquée aux modèles que le chiffrage externe ignore.</p>';
      /* L'écart non écrêté, et lui seul : c'est ce qui fait que les trois
       * montants s'additionnent au centime. `recovered` écrête les négatifs —
       * il décrit ce qui est repris, pas le solde des deux mesures.
       *
       * Jumeau du PDF : les deux lectures ne sont opposées que lorsqu'elles
       * diffèrent. La phrase renvoyait auparavant à un chiffre « cité ailleurs
       * dans ce rapport » qui n'y figurait nulle part, et, sur un périmètre
       * filtré où aucune ligne n'est surévaluée, elle opposait un montant à
       * lui-même. Le seuil, et non une égalité exacte : deux totaux séparés
       * d'un millième s'affichent à l'identique. */
      var phrase = 'Sur l’ensemble des lignes que la grille interne sait valoriser, le ' +
        'chiffrage externe voit ' + fmtUsd(t.internal - t.delta_codeburn) + ' quand la grille ' +
        'en porte ' + fmtUsd(t.internal) + ' : <b>' + fmtUsd(t.delta_codeburn) + ' que le ' +
        'chiffrage externe ne voyait pas</b>. C’est le complément arithmétique, écarts négatifs ' +
        'compris — les trois montants s’additionnent au centime.';
      if (Math.abs(t.recovered - t.delta_codeburn) >= 0.005) {
        phrase += ' Compté autrement — sur les seules lignes où la grille est au-dessus, ' +
          'écarts négatifs exclus — le montant récupéré est de ' + fmtUsd(t.recovered) +
          '. C’est ce que la revalorisation rend visible ; le premier chiffre est le solde ' +
          'des deux mesures.';
      }
      h += '<p class="note">' + phrase + '</p>';
    } else {
      h += '<p class="note"><b>Écart de ' + fmtPct(t.gap_pct) + ' entre les deux chaînes de ' +
        'calcul</b> sur leur périmètre commun (' + fmtUsd(t.common_internal) + ' contre ' +
        fmtUsd(t.common_codeburn) + '). Au-delà de ' + fmtPct(m.reconciliation_tolerance) +
        ', un tarif du référentiel est probablement faux : les montants de ce rapport sont à ' +
        'considérer comme non validés.</p>';
    }

    var reserves = m.reserves.slice();
    reserves.push('<b>Le filtrage ne réapplique aucun tarif.</b> Les montants du payload sont ' +
      'ceux calculés par le rapport ; le dashboard les sélectionne et les additionne dans ' +
      'l’ordre du rapport. Un filtre de compte écarte en outre les modèles non rapportés par ' +
      'compte, faute de savoir à qui les imputer.');
    reserves.push('<b>La période ne s’applique qu’aux sections datées.</b> Les sections 3, ' +
      '5, 7, 8 et 9 s’appuient sur des sources sans date ligne à ligne ; la section 4 relève ' +
      'des transcripts, dont la fenêtre ne recoupe pas celle du collecteur. Ces sections le ' +
      'signalent sur leur bandeau de périmètre plutôt que d’ignorer le filtre en silence.');
    h += '<h3>Réserves</h3><ul class="takeaways"><li>' + reserves.join('</li><li>') + '</li></ul>';

    h += '<h3>Confidentialité</h3><p class="note">Ce document est <b>nominatif</b> : il associe ' +
      'un identifiant de compte à un montant. Il est produit dans <code>output/</code>, ' +
      'répertoire exclu de git, et n’a pas vocation à être versé au dépôt ni diffusé hors du ' +
      'pilotage de la démarche. Il ne contient ni chemin de projet, ni identifiant de session, ' +
      'ni requête.</p>';
    return h;
  };

  /* ══ Interface ══════════════════════════════════════════════════════════ */

  var _payload = null, _state = null;

  function render() {
    var v = compute(_payload, _state);
    ['s1', 's2', 's3', 's4', 's5', 's6', 's7', 's8', 's9', 's10'].forEach(function (id) {
      var cible = document.getElementById(id + '-body');
      if (cible) cible.innerHTML = S[id](v);
    });
    var etat = document.getElementById('etat');
    if (etat) {
      etat.innerHTML = v.empty
        ? 'Aucune donnée sur ce périmètre'
        : '<b>' + fmtUsd(v.sub.bounds ? v.dated : v.totals.fleet) + '</b> sur ' +
        (v.sub.allUsers ? 'l’ensemble de la flotte' : fmtInt(_state.users.length) + ' ' +
          pluriel(_state.users.length, 'compte')) +
        (v.sub.bounds ? ' · ' + esc(v.sub.bounds.label) : '');
    }
    bindTips();
  }

  function bindTips() {
    var tipEl = document.getElementById('tip');
    if (!tipEl) return;
    var cibles = document.querySelectorAll('svg.chart .hit');
    Array.prototype.forEach.call(cibles, function (el) {
      el.addEventListener('mouseenter', function (ev) {
        var brut = el.getAttribute('data-tip') || '';
        var lignes = brut.split('\n');
        tipEl.innerHTML = '<div class="t">' + esc(lignes[0]) + '</div>' +
          lignes.slice(1).map(function (l) { return '<div class="r">' + esc(l) + '</div>'; }).join('');
        tipEl.style.opacity = '1';
        place(ev);
      });
      el.addEventListener('mousemove', place);
      el.addEventListener('mouseleave', function () { tipEl.style.opacity = '0'; });
    });
    function place(ev) {
      var x = ev.clientX + 14, y = ev.clientY + 14;
      var r = tipEl.getBoundingClientRect();
      if (x + r.width > window.innerWidth - 8) x = ev.clientX - r.width - 14;
      if (y + r.height > window.innerHeight - 8) y = ev.clientY - r.height - 14;
      tipEl.style.left = x + 'px';
      tipEl.style.top = y + 'px';
    }
  }

  function initTheme() {
    var bouton = document.getElementById('theme');
    if (!bouton) return;
    var stocke = null;
    try { stocke = localStorage.getItem('fleet-theme'); } catch (e) { /* mode privé */ }
    if (stocke === 'light' || stocke === 'dark') {
      document.documentElement.setAttribute('data-theme', stocke);
    }
    function libelle() {
      var actuel = document.documentElement.getAttribute('data-theme');
      bouton.textContent = actuel === 'dark' ? 'Thème clair'
        : (actuel === 'light' ? 'Thème sombre' : 'Basculer le thème');
    }
    libelle();
    bouton.addEventListener('click', function () {
      var actuel = document.documentElement.getAttribute('data-theme');
      var suivant = actuel === 'dark' ? 'light'
        : (actuel === 'light' ? 'dark'
          : (window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches
            ? 'light' : 'dark'));
      document.documentElement.setAttribute('data-theme', suivant);
      try { localStorage.setItem('fleet-theme', suivant); } catch (e) { /* mode privé */ }
      libelle();
    });
  }

  function init() {
    var noeud = document.getElementById('fleet-data');
    if (!noeud) return;
    _payload = JSON.parse(noeud.textContent);
    _state = defaultState(_payload);

    var selUsers = document.getElementById('f-users');
    _payload.meta.users.forEach(function (u) {
      var o = document.createElement('option');
      o.value = u; o.textContent = u; o.selected = true;
      selUsers.appendChild(o);
    });
    selUsers.addEventListener('change', function () {
      _state.users = Array.prototype.filter.call(selUsers.options, function (o) {
        return o.selected;
      }).map(function (o) { return o.value; });
      render();
    });

    var selPeriode = document.getElementById('f-period');
    function opt(valeur, texte) {
      var o = document.createElement('option');
      o.value = valeur; o.textContent = texte;
      selPeriode.appendChild(o);
    }
    opt('all', 'Toute la période');
    if (_payload.meta.months.length) {
      opt('rate', _payload.meta.run_rate_days + ' derniers jours');
      _payload.meta.months.forEach(function (m) { opt(m, moisFr(m)); });
    }
    selPeriode.addEventListener('change', function () {
      _state.period = selPeriode.value;
      render();
    });

    document.getElementById('reset').addEventListener('click', function () {
      _state = defaultState(_payload);
      Array.prototype.forEach.call(selUsers.options, function (o) { o.selected = true; });
      selPeriode.value = 'all';
      render();
    });

    initTheme();
    render();
  }

  var api = {
    NBSP: NBSP,
    fmtInt: fmtInt, fmtUsd: fmtUsd, fmtPct: fmtPct, fmtTokens: fmtTokens,
    fmtRatio: fmtRatio, moisFr: moisFr, deMois: deMois, pluriel: pluriel,
    moisConsecutifs: moisConsecutifs, ordreDeGrandeur: ordreDeGrandeur,
    median: median, quantile9: quantile9, meanUsd: meanUsd, exactSum: exactSum,
    esc: esc, safeDiv: safeDiv,
    defaultState: defaultState, subset: subset, compute: compute,
    sections: S, init: init
  };

  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', init);
    } else {
      init();
    }
  }

  return api;
})();

if (typeof module !== 'undefined' && module.exports) module.exports = FleetDash;
