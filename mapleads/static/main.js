"use strict";
const $ = (s) => document.querySelector(s),
  $$ = (s) => Array.from(document.querySelectorAll(s));
const esc = (x) =>
  String(x ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const icon = (k) => '<i data-lucide="' + k + '"></i>',
  icons = () => lucide.createIcons();
const btn = (k, t, primary = false) =>
  '<button data-action="' +
  k +
  '" class="' +
  (primary ? "primary" : "") +
  '">' +
  t +
  "</button>";
const url = (href, t) =>
  /^https?:\/\//i.test(href)
    ? '<a href="' +
      esc(href) +
      '" target="_blank" rel="noopener noreferrer">' +
      esc(t) +
      "</a>"
    : "";
const select = (id, items, v) =>
  '<select id="' +
  id +
  '">' +
  Object.entries(items)
    .map(
      ([k, t]) =>
        '<option value="' +
        esc(k) +
        '" ' +
        (k == v ? "selected" : "") +
        ">" +
        esc(t) +
        "</option>",
    )
    .join("") +
  "</select>";
const options = (arr) => Object.fromEntries(arr.map((k) => [k, k]));
const check = (id, t, value = false) =>
  '<label><input id="' +
  id +
  '" type="checkbox" ' +
  (value ? "checked" : "") +
  ">" +
  t +
  "</label>";
const modal = $("#modal"),
  form = $("#params"),
  field = (k) => form.elements.namedItem(k);
const socials = ["instagram", "facebook", "linkedin", "tiktok", "youtube", "x"],
  tech = [
    "analytics",
    "fb_pixel",
    "gtm",
    "google_ads_tag",
    "bing_ads",
    "linkedin_insight",
    "tiktok_pixel",
    "woocommerce",
  ];
const names = {
  total: "Empresas",
  email: "Com e-mail",
  phone: "Com telefone",
  website: "Com website",
  no_site: "Sem website",
  instagram: "Instagram",
  ads: "Tags de anúncios",
};
let state,
  scope = {},
  filter = {},
  counts = {},
  rows = [],
  box,
  page = 1,
  sort = {},
  seq = 0,
  selected = new Set(),
  all = false,
  stream,
  area,
  table,
  timer,
  toastTimer,
  tiles,
  heat = false,
  layerSeq = 0,
  extra = {},
  current;
const tags = { cities: [], keywords: [] };
document.addEventListener("keydown", (e) => {
  if (e.key == "Escape" && map._container.contains(e.target)) map.closePopup();
});
function toast(t) {
  const el = modal.open ? $("#message") : $("#toast");
  el.hidden = false;
  el.textContent = t;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (el.hidden = true), 5000);
}
window.addEventListener("unhandledrejection", (e) => toast(e.reason.message));
async function api(k, data = {}) {
  const r = await fetch("api/" + k, {
    method: "POST",
    headers: { "X-CSRFToken": parent.document.querySelector('meta[name=csrf-token]').content, "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
  const res = await r.json().catch(() => ({ error: "Falha HTTP " + r.status }));
  if (!r.ok) throw Error(res.error || "Falha ao acessar o servidor");
  return res;
}
function show(title, body, drawer = false) {
  modal.className = drawer ? "drawer" : "";
  modal.innerHTML =
    '<div class="row"><h2>' +
    esc(title) +
    '</h2><button class="ml-auto" data-action="close">×</button></div><p id="message" class="red" hidden></p>' +
    body;
  if (!modal.open) modal.showModal();
  modal.scrollTop = 0;
  icons();
}
function addTags(k, value) {
  for (let t of value.split(/[,;\n\t]+/)) {
    t = t.trim().replace(/^"|"$/g, "");
    if (t && !tags[k].some((v) => v.toLowerCase() == t.toLowerCase()))
      tags[k].push(t);
  }
  renderTags(k);
}
function renderTags(k) {
  const host = $("#" + k);
  host.className = "tags";
  host.innerHTML =
    tags[k]
      .map(
        (v, i) =>
          '<button type="button" data-index="' +
          i +
          '">' +
          esc(v) +
          " ×</button>",
      )
      .join("") +
    '<input placeholder="' +
    (k == "cities" ? "Cidade ou cidades" : "Ex. Dentistas") +
    '"><button type="button" class="upload" title="Importar CSV ou TXT">' +
    icon("upload") +
    '</button><input type="file" accept=".txt,.csv" hidden>';
  const input = host.querySelector("input"),
    file = host.querySelector("[type=file]");
  host.querySelector(".upload").onclick = () => file.click();
  file.onchange = async () => addTags(k, await file.files[0].text());
  host.querySelectorAll("[data-index]").forEach(
    (b) =>
      (b.onclick = () => {
        tags[k].splice(+b.dataset.index, 1);
        renderTags(k);
      }),
  );
  input.onkeydown = (e) => {
    if (["Enter", ",", ";"].includes(e.key)) {
      e.preventDefault();
      addTags(k, input.value);
      host.querySelector("input").focus();
    }
  };
  input.onpaste = (e) => {
    e.preventDefault();
    addTags(k, e.clipboardData.getData("text"));
  };
  input.onblur = () => {
    if (input.value.trim())
      setTimeout(() => {
        if (input.isConnected) addTags(k, input.value);
      }, 150);
  };
  icons();
}
function config() {
  for (const k in tags) {
    const val = $("#" + k + " input").value;
    if (val) addTags(k, val);
  }
  const o = { ...extra, ...tags, area };
  for (const el of form.elements)
    if (el.name && el.name != "custom")
      o[el.name] =
        el.type == "checkbox"
          ? el.checked
          : el.type == "number"
            ? el.value === ""
              ? ["lat", "lon"].includes(el.name)
                ? null
                : 0
              : +el.value
            : el.value;
  o.limit = +o.limit < 0 ? +field("custom").value : +o.limit;
  return o;
}
function loadConfig(o = {}) {
  extra = Object.fromEntries(
    Object.entries(o).filter(
      ([key]) => !field(key) && !["keywords", "cities", "area"].includes(key),
    ),
  );
  form.reset();
  clearArea();
  for (const k in tags) {
    tags[k] = [...(o[k] || [])];
    renderTags(k);
  }
  for (const [k, v] of Object.entries(o)) {
    const el = field(k);
    if (!el) continue;
    if (el.type == "checkbox") el.checked = v;
    else el.value = v ?? "";
  }
  if (field("limit").selectedIndex < 0) {
    field("limit").value = -1;
    field("custom").value = o.limit;
  }
  field("limit").onchange();
  area = o.area || null;
  if (area) drawn.addLayer(L.geoJSON(area));
}
field("limit").onchange = () =>
  (field("custom").hidden = field("limit").value != "-1");
form.onsubmit = (e) => e.preventDefault();
function syncFilters() {
  $("#q").value = filter.q || "";
}
function toggle(k) {
  let a = filter.quick || [];
  filter.quick = a.includes(k) ? a.filter((t) => t != k) : [...a, k];
  if (k == "total") {
    filter = {};
    syncFilters();
  }
  changed();
}
const query = () => ({ ...scope, ...filter, ...sort });
const selection = () =>
  all ? { ...query(), except: [...selected] } : { ids: [...selected] };
function updateSelected() {
  $("#selected").textContent =
    (all ? counts.total - selected.size : selected.size) || "Seleção";
  $("#saveSendra").disabled = !(all ? counts.total - selected.size : selected.size);
  $$(".pick").forEach((el) => (el.checked = all !== selected.has(+el.value)));
  if ($("#pickPage"))
    $("#pickPage").checked =
      !!rows.length && rows.every((d) => all !== selected.has(d.id));
}
function clearSelection() {
  all = false;
  selected.clear();
  updateSelected();
}
function changed() {
  page = 1;
  clearSelection();
  refresh(true);
}
function delayed() {
  clearTimeout(timer);
  timer = setTimeout(changed, 350);
}
$("#q").oninput = (e) => {
  filter.q = e.target.value;
  delayed();
};
$("#size").onchange = changed;
const map = L.map("map", { zoomControl: false, maxZoom: 19 }).setView(
  [-23.55, -46.64],
  12,
);
L.control.zoom({ position: "topleft" }).addTo(map);
const drawn = L.featureGroup().addTo(map),
  cluster = L.markerClusterGroup({
    iconCreateFunction: (c) => clusterIcon(c.getChildCount()),
  }).addTo(map);
const clusterIcon = (n) =>
  L.divIcon({ className: "cluster", html: String(n), iconSize: [32, 32] });
let heatLayer,
  markers = {};
L.drawLocal.draw.toolbar.buttons = {
  circle: "Círculo",
  rectangle: "Retângulo",
  polygon: "Polígono",
  marker: "Ponto",
};
map.addControl(
  new L.Control.Draw({
    draw: {
      polyline: false,
      circlemarker: false,
      marker: false,
      polygon: { allowIntersection: false, showArea: false },
      rectangle: { showArea: false },
    },
    edit: false,
  }),
);
function clearArea() {
  area = null;
  drawn.clearLayers();
  for (const k of ["lat", "lon", "radius"]) field(k).value = "";
}
function choose(layer) {
  clearArea();
  drawn.addLayer(layer);
  const center = layer.getLatLng
    ? layer.getLatLng()
    : layer.getBounds().getCenter();
  field("lat").value = center.lat;
  field("lon").value = center.lng;
  if (layer instanceof L.Circle)
    field("radius").value = layer.getRadius() / 1000;
  else if (!layer.getLatLng) area = layer.toGeoJSON().geometry;
  toast(
    "Área selecionada para a próxima pesquisa. Coordenadas têm prioridade sobre cidades.",
  );
}
map.on("draw:created", (e) => choose(e.layer));
map.on("contextmenu", (e) => choose(L.circleMarker(e.latlng, { radius: 6 })));
map
  .on("locationfound", (e) => map.setView(e.latlng, 14))
  .on("locationerror", (e) => toast(e.message));
function center() {
  if (box?.length)
    map.fitBounds(
      [
        [box[1], box[0]],
        [box[3], box[2]],
      ],
      { padding: [40, 40], maxZoom: 16, animate: false },
    );
}
function pinColor(d) {
  const attr = $("#color").value,
    has = (k) => attr == "auto" || attr == k;
  return has("ads") && d.ads
    ? "#9333ea"
    : has("site") && !d.website
      ? "#dc2626"
      : has("email") && d.email
        ? "#16a34a"
        : has("phone") && d.phone
          ? "#2563eb"
          : attr == "auto" && !d.phone && !d.email
            ? "#64748b"
            : "#f97316";
}
async function plot() {
  if ($("#geo").hidden) return;
  const n = ++layerSeq,
    b = map.getBounds(),
    data = await api("map", {
      filter: {
        ...query(),
        bounds: [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()],
      },
    });
  if (n != layerSeq) return;
  cluster.clearLayers();
  markers = {};
  if (heatLayer) map.removeLayer(heatLayer);
  if (heat) {
    heatLayer = L.heatLayer(
      data.map((d) => [d.y, d.x, d.amount || 1]),
      { radius: 25 },
    ).addTo(map);
    return;
  }
  cluster.addLayers(
    data.map((d) => {
      const marker = L.marker([d.y, d.x], {
        icon: d.amount
          ? clusterIcon(d.amount)
          : L.divIcon({
              className: "",
              html:
                '<div class="pin" style="background:' +
                pinColor(d) +
                '"></div>',
              iconSize: [21, 21],
              iconAnchor: [10, 22],
            }),
      });
      if (d.amount)
        return marker.on("click", () =>
          map.setView(marker.getLatLng(), map.getZoom() + 2),
        );
      markers[d.id] = marker;
      return marker.on("click", () => popup(d.id));
    }),
  );
}
async function popup(id) {
  const d = await api("business", { id });
  current = d;
  const links = socials
    .filter((k) => d[k])
    .map((k) => url(d[k], labels[k]))
    .join(" · ");
  L.popup({ maxWidth: 310, autoPan: false })
    .setLatLng([+d.latitude, +d.longitude])
    .setContent(
      "<b>" +
        esc(d.title) +
        "</b><br>" +
        [
          d.category,
          "★ " + (d.review_rating || "—") + " (" + (d.review_count || 0) + ")",
          d.address,
          d.phone,
          d.email,
        ]
          .map(esc)
          .join("<br>") +
        "<br>" +
        links +
        "<br>" +
        url(d.link, "Google Maps") +
        " " +
        url(d.website, "Website") +
        '<div class="row">' +
        btn("detail", "Detalhes") +
        btn("copy", "Copiar e-mail") +
        btn("addOne", "+ Lista") +
        "</div>" + sendraContactLink(d),
    )
    .openOn(map);
}
map.on("moveend", plot);
$("#color").onchange = plot;
function resize() {
  map.invalidateSize();
  if (table?.initialized) table.redraw();
}
$("#grip").onpointerdown = (e) => {
  e.target.setPointerCapture(e.pointerId);
  e.target.onpointermove = (ev) => {
    $("#geo").style.height =
      Math.max(80, Math.min(innerHeight - 340, ev.clientY - 60)) + "px";
    resize();
  };
};
$("#grip").onpointerup = (e) => (e.target.onpointermove = null);
function columns() {
  const pref = JSON.parse(localStorage[location.pathname+'cols'] || "{}");
  const defaults = [
    "title",
    "category",
    "email",
    "phone",
    "website",
    "review_rating",
    "review_count",
    "score",
  ];
  const order = [
    ...new Set([...(pref.order || []), ...defaults, ...Object.keys(labels)]),
  ].filter((k) => labels[k]);
  const keys = order
    .filter((k) => (pref.keys || defaults).includes(k))
    .sort(
      (a, b) =>
        Number(pref.pin?.includes(b) || 0) - Number(pref.pin?.includes(a) || 0),
    );
  return [
    {
      title: '<input id="pickPage" type="checkbox" title="Selecionar página">',
      width: 44,
      headerSort: false,
      frozen: true,
      formatter: (c) =>
        '<input type="checkbox" class="pick" value="' +
        c.getRow().getData().id +
        '">',
    },
    ...keys.map((k) => ({
      title: labels[k] + (sort.sort == k ? (sort.desc ? " ↓" : " ↑") : ""),
      field: k,
      width:
        pref.width?.[k] ||
        {
          title: 225,
          email: 205,
          website: 170,
          review_rating: 78,
          review_count: 100,
          score: 75,
        }[k] ||
        145,
      frozen: !!pref.pin?.includes(k),
      headerSort: false,
      headerClick: () => {
        sort = { sort: k, desc: sort.sort == k ? !sort.desc : false };
        table.setColumns(columns());
        page = 1;
        refresh();
      },
      formatter: (c) => {
        const v = c.getValue(),
          t = esc(typeof v == "object" ? JSON.stringify(v) : v);
        if (k == "title") return '<button class="company">' + t + "</button>";
        if (k == "score")
          return (
            '<span title="' +
            (v >= 80 ? "Alta" : v >= 60 ? "Boa" : v >= 40 ? "Média" : "Baixa") +
            '" class="badge" style="background:' +
            (v >= 80
              ? "#dcfce7;color:#15803d"
              : v >= 60
                ? "#dbeafe;color:#1d4ed8"
                : v >= 40
                  ? "#ffedd5;color:#c2410c"
                  : "#e2e8f0;color:#475569") +
            '">' +
            t +
            "</span>"
          );
        if (k == "review_rating" && v)
          return '<span style="color:#eab308">★</span> ' + t;
        return url(v, v) || t || "—";
      },
    })),
    {
      title: "Ações",
      formatter: () => '<button class="company">Detalhes</button>',
      headerSort: false,
      width: 95,
    },
  ];
}
function buildTable() {
  table = new Tabulator("#grid", {
    data: [],
    columns: columns(),
    height: "100%",
    movableColumns: true,
    placeholder: "Nenhuma empresa encontrada",
    columnDefaults: { tooltip: (c) => String(c.getValue() ?? "") },
  });
  table.on("rowClick", (e, row) => {
    if (e.target.closest("a,input")) return;
    const d = row.getData();
    current = d;
    if (d.latitude && d.longitude) {
      map.setView([+d.latitude, +d.longitude], 17, { animate: false });
      popup(d.id);
    }
    if (e.target.closest(".company")) detail(d.id);
  });
  table.on("cellDblClick", (e, c) => copy(c.getValue()));
  for (const evt of ["columnMoved", "columnResized"])
    table.on(evt, () => {
      const cols = table.getColumns().filter((c) => c.getField());
      localStorage[location.pathname+'cols'] = JSON.stringify({
        ...JSON.parse(localStorage[location.pathname+'cols'] || "{}"),
        order: cols.map((c) => c.getField()),
        width: Object.fromEntries(
          cols.map((c) => [c.getField(), c.getWidth()]),
        ),
      });
    });
  table.on("renderComplete", updateSelected);
  $("#grid").addEventListener("change", (e) => {
    if (!e.target.matches("#pickPage,.pick")) return;
    const ids =
      e.target.id == "pickPage" ? rows.map((d) => d.id) : [+e.target.value];
    ids.forEach((id) =>
      e.target.checked != all ? selected.add(id) : selected.delete(id),
    );
    updateSelected();
  });
}
async function refresh(fit = false) {
  const ticket = ++seq,
    size = +$("#size").value;
  $("#grid").classList.add("loading");
  const data = await api("results", { filter: { ...query(), size, page } });
  if (ticket != seq) return;
  ({ counts, box, data: rows } = data);
  $("#grid").classList.remove("loading");
  if (page > 1 && !rows.length) {
    page = 1;
    return refresh(fit);
  }
  await table.replaceData(rows);
  updateSelected();
  const active = (k) => (filter.quick?.includes(k) ? "on" : "");
  $("#stats").innerHTML = Object.keys(names)
    .map(
      (k, i) =>
        '<button class="' +
        active(k) +
        '" data-key="' +
        k +
        '">' +
        icon(
          [
            "building-2",
            "mail",
            "phone",
            "globe",
            "globe-lock",
            "instagram",
            "megaphone",
          ][i],
        ) +
        names[k] +
        "<b>" +
        counts[k].toLocaleString("pt-BR") +
        "</b></button>",
    )
    .join("");
  $("#active").textContent = Object.values(filter).reduce(
    (n, v) => n + (typeof v == "object" ? Object.keys(v).length : Number(!!v)),
    0,
  );
  $("#range").textContent =
    (counts.total ? (page - 1) * size + 1 : 0) +
    "–" +
    Math.min(page * size, counts.total) +
    " de " +
    counts.total +
    " empresas";
  $("#page").textContent =
    page + " / " + Math.max(1, Math.ceil(counts.total / size));
  icons();
  if (fit) center();
  plot();
}

async function copy(v) {
  if (!v) return toast("Campo vazio");
  await navigator.clipboard.writeText(String(v));
  toast("Copiado");
}
async function init() {
  state = await api("init");
  return state;
}
function openScope(s, name, f = {}) {
  modal.close();
  stream?.close();
  $("#run").innerHTML = "";
  $("#start").hidden = false;
  scope = s;
  filter = structuredClone(f);
  sort = {};
  $("#caption").textContent = name;
  localStorage[location.pathname+'scope'] = JSON.stringify(s);
  syncFilters();
  changed();
  if (innerWidth < 761) $("aside").hidden = true;
  if (s.sid > 0) watch(s.sid);
}
function watch(id) {
  stream?.close();
  stream = new EventSource("events/" + id);
  let previous = -1;
  stream.onmessage = (e) => {
    const r = JSON.parse(e.data),
      p = r.info,
      active = ["Na fila", "Executando", "Pausada"].includes(r.status);
    $("#start").hidden = active;
    if (!active) {
      stream.close();
      $("#run").innerHTML = "";
      if (previous >= 0 || p.error) toast(r.status + " " + (p.error || ""));
    } else {
      const eta = p.done
        ? Math.ceil((r.duration * (p.total - p.done)) / p.done)
        : null;
      $("#run").innerHTML =
        "<b>" +
        esc(r.status == "Pausada" ? r.status : p.stage || r.status) +
        "</b>" +
        (p.engine_percent ? " · Maps " + p.engine_percent + "%" : "") +
        "<progress " +
        (p.total ? 'value="' + p.done + '" max="' + p.total + '"' : "") +
        "></progress><small>" +
        r.duration +
        "s " +
        (eta ? "· ~" + eta + "s restantes" : "") +
        " · " +
        (p.done || 0) +
        "/" +
        (p.total || "—") +
        " combinações · " +
        (p.areas || 0) +
        " áreas · " +
        (p.keywords || 0) +
        " termos · " +
        (p.cities || 0) +
        " cidades<br>" +
        (Number(p.found || 0) + Number(p.engine_found || 0)) +
        " encontradas · " +
        r.amount +
        " únicas · " +
        r.emails +
        " com e-mail<br>" +
        (p.sites || 0) +
        " sites · " +
        (p.duplicates || 0) +
        " duplicadas · " +
        (p.errors || 0) +
        ' erros</small><div class="row">' +
        (r.status == "Pausada"
          ? btn("resume", "Continuar")
          : btn("pause", "Pausar")) +
        btn("cancel", "Cancelar") +
        "</div>";
    }
    if (previous != -1 && (r.amount != previous || !active)) refresh(true);
    previous = r.amount;
  };
}
async function start(c = config()) {
  const { id } = await api("search", { config: c });
  openScope({ sid: id }, c.keywords.join(", "));
  toast("Pesquisa enviada à fila");
}
async function historyView() {
  await init();
  show(
    "Histórico",
    state.saved
      .map(
        (s) =>
          '<div class="row">' +
          btn("saved-" + s.id, esc(s.d.name)) +
          btn("delSaved-" + s.id, "Excluir") +
          "</div>",
      )
      .join("") +
      state.history
        .map(
          (r) =>
            '<div class="entry"><b>' +
            esc(r.name) +
            "</b> · " +
            esc(r.status) +
            "<small>" +
            esc([...r.config.keywords, ...r.config.cities].join(" · ")) +
            " · " +
            new Date(r.created).toLocaleString("pt-BR") +
            " · " +
            r.duration +
            "s<br>" +
            r.amount +
            " empresas · " +
            r.emails +
            " com e-mail · " +
            r.phones +
            " com telefone</small>" +
            esc(r.info.error || "") +
            '<div class="row">' +
            [
              ["open", "Abrir"],
              ["again", "Repetir"],
              ["duplicate", "Duplicar"],
              ["onlyNew", "Só novas"],
              ["exportSearch", "Exportar"],
              ["renameSearch", "Renomear"],
              ["deleteSearch", "Excluir"],
            ]
              .map(([k, t]) => btn(k + "-" + r.id, t))
              .join("") +
            "</div></div>",
        )
        .join("") || "Nenhuma pesquisa salva.",
  );
}
async function lists(add = false) {
  await init();
  show(
    add ? "Adicionar à lista" : "Listas",
    '<div class="row">' +
      btn("create", "+ Criar lista", true) +
      (add ? "" : btn("dynamic", "Salvar filtros como lista dinâmica")) +
      "</div>" +
      state.lists
        .filter((l) => !add || !l.filters)
        .map(
          (l) =>
            '<div class="entry"><b>' +
            esc(l.name) +
            "</b>" +
            (l.filters ? " · dinâmica" : "") +
            '<div class="row">' +
            (add
              ? btn("put-" + l.id, "Adicionar", true)
              : btn("list-" + l.id, "Abrir") +
                btn("exportList-" + l.id, "Exportar") +
                btn("renameList-" + l.id, "Renomear") +
                btn("deleteList-" + l.id, "Excluir")) +
            "</div></div>",
        )
        .join(""),
  );
}
let target;
const tabs = {
  "Visão geral": [
    "title",
    "category",
    "review_rating",
    "review_count",
    "score",
    "calculation",
    "intent_score",
    "source",
    "collected",
    "history",
  ],
  Contatos: [
    "emails",
    "phone",
    "mobile",
    "whatsapp",
    "website",
    "domain",
    "provider",
    "mx",
    "email_host",
    "generic",
    "free",
    "corporate",
  ],
  "Redes sociais": socials,
  Tecnologias: ["technologies", "cms", ...tech],
  Localização: [
    "address",
    "borough",
    "city",
    "state",
    "postal_code",
    "country",
    "latitude",
    "longitude",
    "place_id",
  ],
  Observações: [],
};
function sendraContactLink(d) {
  if (!d.sendra_url) return "";
  return '<a class="sendra-contact" href="' + esc(d.sendra_url) +
    '" target="_blank" rel="noopener noreferrer">Abrir contato na Sendra &#8599;</a>';
}

async function detail(id, tab = 0) {
  const d = (current = await api("business", { id }));
  const fields = Object.values(tabs)[tab];
  show(
    d.title,
    sendraContactLink(d) +
      '<div class="row">' +
      url(d.link, "Abrir no Google Maps") +
      btn("addOne", "+ Lista") +
      btn("update", "Atualizar dados") +
      '</div><div class="tabbar">' +
      Object.keys(tabs)
        .map((t, i) => btn("tab-" + i, t, i == tab))
        .join("") +
      "</div>" +
      (fields.length
        ? fields
            .map((k) => {
              const v = d[k],
                value = typeof v == "object" ? JSON.stringify(v) : v;
              return (
                '<div class="entry"><small>' +
                esc(labels[k] || "Pesquisas") +
                "</small>" +
                (url(v, v) || esc(value ?? "—")) +
                " " +
                (v ? btn("copyField-" + k, "Copiar") : "") +
                "</div>"
              );
            })
            .join("")
        : '<label>Observações<textarea id="notes" rows="5">' +
          esc(d.notes) +
          '</textarea></label><label>Tags<input id="tags" value="' +
          esc(d.tags) +
          '"></label>' +
          check("favorite", "Favoritar", d.favorite) +
          btn("saveNotes", "Salvar", true)),
    true,
  );
}
const models = {
  "Dados completos": [],
  "Somente e-mails": ["email"],
  "Somente telefones": ["phone"],
  "Somente WhatsApp": ["whatsapp"],
  "Somente websites": ["website"],
  "Somente domínios": ["domain"],
  "Empresa + e-mail": ["title", "email"],
  "Empresa + telefone": ["title", "phone"],
  "Empresa + e-mail + telefone": ["title", "email", "phone"],
  "Redes sociais": ["title", ...socials],
  Personalizado: [],
};
let exportBase, prepared;
async function exportView(base = query(), only = false) {
  exportBase = base;
  if (only) {
    prepared = await generate(
      {
        filter: base,
        format: "txt",
        keys: ["email"],
        unique: true,
        split: true,
        required: "email",
        lower: true,
      },
      true,
    );
    if (!prepared) return;
    const total = prepared.written;
    return show(
      "Baixar somente e-mails",
      "<p>" +
        total +
        " e-mails únicos nos resultados filtrados. TXT em UTF-8, um por linha.</p>" +
        btn("downloadEmails", "Baixar TXT", true),
    );
  }
  const { total } = await api("count", { filter: base });
  show(
    "Exportar resultados",
    "<small>" +
      total +
      ' e-mails únicos no filtro atual</small><div class="pair"><label>Escopo' +
      select("scope", {
        filtered: "Resultados filtrados",
        all: "Todos os resultados",
        selected: "Seleção",
        page: "Página atual",
      }) +
      "</label><label>Formato" +
      select(
        "fmt",
        options(["csv", "xlsx", "json", "jsonl", "txt"]),
        state.settings.format,
      ) +
      "</label></div><label>Modelo" +
      select("model", options(Object.keys(models))) +
      '</label><div id="customKeys" class="checks" hidden>' +
      Object.entries(labels)
        .map(([k, l]) => check("key-" + k, esc(l)))
        .join("") +
      '</div><div class="pair"><label>Remover vazios em' +
      select("required", { "": "Manter todos", ...labels }) +
      "</label><label>Separador CSV" +
      select("separator", { ";": "Ponto e vírgula", ",": "Vírgula" }) +
      '</label></div><div class="checks">' +
      check("unique", "Remover duplicados", true) +
      check("lower", "E-mails em minúsculas", true) +
      check("split", "Um e-mail por linha") +
      check("header", "Cabeçalho", true) +
      "</div><small>Use E-mails para todos os endereços ou E-mail para o principal. CSV UTF-8 com BOM para Excel.</small><br>" +
      btn("generate", "Gerar arquivo", true),
  );
  $("#model").onchange = () => {
    $("#customKeys").hidden = $("#model").value != "Personalizado";
    $("#required").value =
      models[$("#model").value].length == 1 ? models[$("#model").value][0] : "";
  };
}
async function generate(o, preview = false) {
  const { id } = await api("export", o);
  show(
    "Preparando arquivo",
    '<progress id="bar"></progress><p id="status">Na fila</p>',
  );
  while (modal.open && $("#bar")) {
    const r = await api("progress", { id });
    if (!modal.open || !$("#bar")) return;
    if (r.status == "Pronto") {
      if (preview) return r;
      modal.close();
      location.href = "download/" + id;
      break;
    }
    if (r.status == "Erro") throw Error("Falha ao gerar arquivo");
    if (!$("#bar")) break;
    $("#status").textContent = r.status;
    if (r.status.includes("/")) {
      const [n, total] = r.status.split("/");
      $("#bar").max = +total;
      $("#bar").value = +n;
    }
    await new Promise((resolve) => setTimeout(resolve, 800));
  }
}
function settingsView() {
  const s = state.settings;
  show(
    "Configurações",
    '<p>Use a barra lateral para definir localização e limite de resultados. Ao salvar, os valores atuais serão os padrões.</p><div class="pair"><label>Mapa' +
      select(
        "providerMap",
        googleKey
          ? options(["OpenStreetMap", "Google"])
          : options(["OpenStreetMap"]),
        s.map,
      ) +
      "</label><label>Geocodificação" +
      select("geocoder", options(["Nominatim", "GeoNames"]), s.geocoder) +
      "</label></div><label>URL dos tiles OpenStreetMap ou compatível" +
      '<input id="tiles" value="' +
      esc(s.tiles || "https://tile.openstreetmap.org/{z}/{x}/{y}.png") +
      '"></label><div class="pair"><label>Retenção em dias (0 mantém)<input id="retention" type="number" min="0" value="' +
      esc(s.retention ?? 0) +
      '"></label><label>Formato padrão' +
      select(
        "format",
        options(["csv", "xlsx", "json", "jsonl", "txt"]),
        s.format,
      ) +
      "</label></div><label>Perfil de oportunidade" +
      select("profile", options(Object.keys(profiles))) +
      '</label><label>Pesos por campo (JSON)<textarea rows="5" id="weights">' +
      esc(JSON.stringify(s.weights || profiles.Sites, null, 2)) +
      '</textarea></label><small>popular = mais de 50 avaliações, rated = nota acima de 4, no_site = sem site, no_ga e no_meta exigem site analisado. Inclua outros campos de presença como instagram ou whatsapp.</small><div class="row">' +
      btn("saveSettings", "Salvar padrões", true) +
      btn("diagnostics", "Diagnóstico dos serviços") +
      '</div><p id="diag"></p>',
  );
  $("#profile").onchange = () =>
    ($("#weights").value = JSON.stringify(
      profiles[$("#profile").value],
      null,
      2,
    ));
}
function columnView() {
  const pref = JSON.parse(localStorage[location.pathname+'cols'] || "{}");
  show(
    "Colunas e filtros",
    "<small>Marque para mostrar. Fixe à esquerda ou filtre por texto. Clique duplo em uma célula para copiar.</small>" +
      btn("applyColumns", "Aplicar", true) +
      Object.entries(labels)
        .map(
          ([k, l]) =>
            '<div class="entry"><div class="pair">' +
            check("show-" + k, esc(l), !!table.getColumn(k)) +
            check("pin-" + k, "Fixar", pref.pin?.includes(k)) +
            '</div><input placeholder="Filtrar ' +
            esc(l) +
            '" data-column="' +
            k +
            '" value="' +
            esc(filter.fields?.[k]) +
            '"></div>',
        )
        .join("") +
      btn("applyColumns", "Aplicar", true),
  );
}
async function action(key) {
  const [k, raw] = key.split("-"),
    id = +raw,
    r = state.history.find((h) => h.id == id),
    l = state.lists.find((h) => h.id == id);
  switch (k) {
    case "close":
      modal.close();
      break;
    case "side":
      $("aside").hidden = !$("aside").hidden;
      resize();
      break;
    case "new":
      loadConfig({ ...state.settings.defaults, keywords: [] });
      openScope({ sid: -1 }, "Nova pesquisa");
      $("aside").hidden = false;
      resize();
      break;
    case "leads":
      openScope({}, "Meus leads");
      break;
    case "start":
      await start();
      break;
    case "clearArea":
      clearArea();
      break;
    case "reset":
      filter = {};
      syncFilters();
      changed();
      break;
    case "save":
      {
        const name = prompt("Nome da pesquisa");
        if (name) {
          await api("save", { name, config: config(), filter });
          toast("Pesquisa salva");
        }
      }
      break;
    case "pause":
    case "resume":
    case "cancel":
      await api("control", { id: scope.sid, cmd: k });
      toast("Comando recebido. A coleta para entre etapas.");
      break;
    case "visible":
      choose(L.rectangle(map.getBounds()));
      break;
    case "locate":
      map.locate();
      break;
    case "center":
      center();
      break;
    case "heat":
      heat = !heat;
      plot();
      break;
    case "full":
      if (document.fullscreenElement) document.exitFullscreen();
      else $("#geo").requestFullscreen();
      break;
    case "map":
      $("#geo").hidden = !$("#geo").hidden;
      resize();
      plot();
      break;
    case "prev":
      if (page > 1) {
        page--;
        refresh();
      }
      break;
    case "next":
      if (page * +$("#size").value < counts.total) {
        page++;
        refresh();
      }
      break;
    case "columns":
      columnView();
      break;
    case "applyColumns": {
      const keys = Object.keys(labels).filter((k) => $("#show-" + k).checked);
      if (!keys.length) throw Error("Selecione uma coluna");
      localStorage[location.pathname+'cols'] = JSON.stringify({
        ...JSON.parse(localStorage[location.pathname+'cols'] || "{}"),
        keys,
        pin: keys.filter((k) => $("#pin-" + k).checked),
      });
      filter.fields = Object.fromEntries(
        $$("[data-column]")
          .filter((el) => el.value)
          .map((el) => [el.dataset.column, el.value]),
      );
      table.setColumns(columns());
      modal.close();
      changed();
      break;
    }
    case "history":
      await historyView();
      break;
    case "open":
      loadConfig(r.config);
      openScope({ sid: id }, r.name);
      break;
    case "again":
    case "onlyNew":
      loadConfig({ ...r.config, exclude: k == "onlyNew" || r.config.exclude });
      await start();
      break;
    case "duplicate":
      loadConfig(r.config);
      modal.close();
      $("aside").hidden = false;
      resize();
      break;
    case "saved": {
      const d = state.saved.find((v) => v.id == id).d;
      loadConfig(d.config);
      filter = d.filter;
      syncFilters();
      changed();
      modal.close();
      $("aside").hidden = false;
      resize();
      break;
    }
    case "deleteSearch":
    case "deleteList":
    case "delSaved":
      if (confirm("Excluir este item? As empresas permanecem na base.")) {
        await api("delete", {
          id,
          kind:
            l && k == "deleteList"
              ? "list"
              : k == "delSaved"
                ? "saved"
                : "search",
        });
        k == "deleteList" ? lists() : historyView();
      }
      break;
    case "renameSearch":
    case "renameList":
      {
        const name = prompt("Novo nome");
        if (name) {
          await api("rename", {
            id,
            kind: k == "renameList" ? "list" : "search",
            name,
          });
          k == "renameList" ? lists() : historyView();
        }
      }
      break;
    case "lists":
      target = null;
      await lists();
      break;
    case "list":
      openScope(l.filters ? {} : { lid: id }, l.name, l.filters || {});
      break;
    case "create":
    case "dynamic":
      {
        const name = prompt("Nome da lista");
        if (name) {
          await api("list", { name, filter: k == "dynamic" ? query() : null });
          lists(!!target);
        }
      }
      break;
    case "bulk":
      show(
        "Seleção",
        btn(
          "all",
          "Selecionar todos os " + counts.total + " resultados filtrados",
        ) +
          '<div class="row">' +
          btn("none", "Limpar seleção") +
          btn("add", "Adicionar à lista") +
          btn("tag", "Aplicar tags") +
          (scope.lid ? btn("remove", "Remover da lista") : "") +
          btn("erase", "Excluir empresas") +
          "</div>",
      );
      break;
    case "all":
    case "none":
      all = k == "all";
      selected.clear();
      updateSelected();
      modal.close();
      break;
    case "addOne":
    case "add":
      target = k == "addOne" ? { ids: [current.id] } : selection();
      await lists(true);
      break;
    case "put":
      await api("add", { id, filter: target });
      target = null;
      modal.close();
      toast("Lista atualizada");
      break;
    case "remove":
    case "erase":
      if (confirm("Confirmar ação sobre a seleção?")) {
        await api(k, { id: scope.lid, filter: selection() });
        modal.close();
        changed();
      }
      break;
    case "tag":
      {
        const tags = prompt("Tags separadas por vírgula");
        if (tags) {
          await api("edit", { filter: selection(), data: { tags } });
          modal.close();
          refresh();
        }
      }
      break;
    case "detail":
      detail(current.id);
      break;
    case "tab":
      detail(current.id, id);
      break;
    case "copy":
      copy(current.email);
      break;
    case "copyField":
      copy(current[raw]);
      break;
    case "saveNotes":
      await api("edit", {
        filter: { ids: [current.id] },
        data: {
          tags: $("#tags").value,
          notes: $("#notes").value,
          favorite: $("#favorite").checked,
        },
      });
      modal.close();
      refresh();
      break;
    case "update":
      await start({
        ...config(),
        keywords: [current.title],
        cities: [current.city || current.address].filter(Boolean),
        lat: current.latitude || null,
        lon: current.longitude || null,
        area: null,
        radius: 0,
        grid: 0,
        deep_scan: false,
        limit: 1,
        exclude: false,
      });
      break;
    case "exportSearch":
      await exportView({ sid: id });
      break;
    case "exportList":
      await exportView(l.filters || { lid: id });
      break;
    case "export":
    case "emails":
      await exportView(query(), k == "emails");
      break;
    case "downloadEmails":
      modal.close();
      location.href = "download/" + prepared.id;
      break;
    case "generate": {
      const model = $("#model").value,
        keys =
          model == "Personalizado"
            ? Object.keys(labels).filter((k) => $("#key-" + k).checked)
            : models[model];
      if (model == "Personalizado" && !keys.length)
        throw Error("Escolha colunas");
      await generate({
        filter: {
          filtered: exportBase,
          all: { sid: exportBase.sid, lid: exportBase.lid },
          selected: selection(),
          page: { ids: rows.map((d) => d.id) },
        }[$("#scope").value],
        keys,
        format: $("#fmt").value,
        required: $("#required").value,
        separator: $("#separator").value,
        ...Object.fromEntries(
          ["unique", "split", "lower", "header"].map((k) => [
            k,
            $("#" + k).checked,
          ]),
        ),
      });
      break;
    }
    case "exports":
      await init();
      show(
        "Exportações",
        state.exports
          .map(
            (o) =>
              '<div class="entry">' +
              new Date(o.created).toLocaleString("pt-BR") +
              " · " +
              esc(o.fmt) +
              " · " +
              (o.status == "Pronto"
                ? '<a href="download/' + o.id + '">Baixar</a>'
                : esc(o.status)) +
              "</div>",
          )
          .join("") || "Nenhum arquivo gerado.",
      );
      break;
    case "settings":
      settingsView();
      break;
    case "diagnostics":
      $("#diag").textContent = "Verificando…";
      $("#diag").textContent = Object.entries(await api("diagnostics"))
        .map(([k, v]) => k + " " + (v ? "✓" : "✗"))
        .join(" · ");
      break;
    case "saveSettings": {
      const defaults = config();
      defaults.keywords = [];
      defaults.area = null;
      defaults.lat = defaults.lon = null;
      const data = {
        map: $("#providerMap").value,
        geocoder: $("#geocoder").value,
        tiles: $("#tiles").value,
        retention: +$("#retention").value,
        format: $("#format").value,
        weights: JSON.parse($("#weights").value),
        defaults,
      };
      await api("settings", { data });
      location.reload();
      break;
    }
  }
}
document.addEventListener("click", (e) => {
  const b = e.target.closest("[data-action],[data-key]");
  if (!b) return;
  e.preventDefault();
  if (b.dataset.key) toggle(b.dataset.key);
  else action(b.dataset.action);
});
document.addEventListener("fullscreenchange", () => setTimeout(resize, 150));
async function boot() {
  icons();
  await init();
  if (state.settings.map == "Google" && googleKey) {
    try {
      for (const src of [
        "https://maps.googleapis.com/maps/api/js?key=" +
          encodeURIComponent(googleKey),
        "static/Leaflet.GoogleMutant.js",
      ]) {
        await new Promise((ok, fail) => {
          const script = document.createElement("script");
          script.src = src;
          script.onload = ok;
          script.onerror = fail;
          document.head.append(script);
        });
      }
      tiles = L.gridLayer.googleMutant({ type: "roadmap" }).addTo(map);
    } catch {
      toast("Falha no Google Maps. Usando OpenStreetMap.");
    }
  }
  if (!tiles)
    tiles = L.tileLayer(
      state.settings.tiles || "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
      {
        maxZoom: 19,
        attribution:
          '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
      },
    ).addTo(map);
  const saved = JSON.parse(localStorage[location.pathname+'scope'] || "null") || {},
    r =
      state.history.find((r) => r.id == saved.sid) ||
      state.history.find((r) =>
        ["Executando", "Na fila", "Pausada"].includes(r.status),
      );
  loadConfig(r?.config || { ...state.settings.defaults, keywords: [] });
  buildTable();
  table.on("tableBuilt", () =>
    openScope(
      r ? { sid: r.id } : saved.lid ? { lid: saved.lid } : {},
      r?.name || "Resultados",
    ),
  );
  if (innerWidth < 761) $("aside").hidden = true;
  resize();
}
boot();

function setupStates() {
  const states = {
    AC: "Acre",
    AL: "Alagoas",
    AP: "Amapá",
    AM: "Amazonas",
    BA: "Bahia",
    CE: "Ceará",
    DF: "Distrito Federal",
    ES: "Espírito Santo",
    GO: "Goiás",
    MA: "Maranhão",
    MT: "Mato Grosso",
    MS: "Mato Grosso do Sul",
    MG: "Minas Gerais",
    PA: "Pará",
    PB: "Paraíba",
    PR: "Paraná",
    PE: "Pernambuco",
    PI: "Piauí",
    RJ: "Rio de Janeiro",
    RN: "Rio Grande do Norte",
    RS: "Rio Grande do Sul",
    RO: "Rondônia",
    RR: "Roraima",
    SC: "Santa Catarina",
    SP: "São Paulo",
    SE: "Sergipe",
    TO: "Tocantins",
  };
  const input = field("state"),
    country = field("country"),
    list = $("#uf-options");
  const fold = (v) =>
    v
      .trim()
      .toLowerCase()
      .normalize("NFD")
      .replace(/[\u0300-\u036f]/g, "");
  const brazil = () => country.value.trim().toUpperCase() === "BR";
  let active = -1;
  function close() {
    active = -1;
    list.hidden = true;
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
  }
  function highlight(i) {
    active = i;
    const el = list.children[i];
    for (const item of list.children)
      item.setAttribute("aria-selected", String(item === el));
    input.setAttribute("aria-activedescendant", el.id);
    el.scrollIntoView({ block: "nearest" });
  }
  function showList() {
    close();
    if (!brazil()) return;
    const q = fold(input.value);
    const matches = Object.keys(states).filter(
      (uf) => fold(uf).startsWith(q) || fold(states[uf]).includes(q),
    );
    matches.sort((a, b) => Number(fold(b) === q) - Number(fold(a) === q));
    list.innerHTML = matches
      .map(
        (uf) =>
          '<div role="option" id="uf-' +
          uf +
          '" data-uf="' +
          uf +
          '"><b>' +
          uf +
          "</b>" +
          states[uf] +
          "</div>",
      )
      .join("");
    if (!matches.length) return;
    list.hidden = false;
    list.scrollTop = 0;
    input.setAttribute("aria-expanded", "true");
    if (q) highlight(0);
  }
  function choose(uf) {
    input.value = uf;
    close();
    input.dispatchEvent(new Event("change", { bubbles: true }));
  }
  input.addEventListener("focus", showList);
  input.addEventListener("click", showList);
  input.addEventListener("input", showList);
  input.addEventListener("blur", () => {
    close();
    if (!brazil()) return;
    const q = fold(input.value);
    const uf = Object.keys(states).find(
      (k) => fold(k) === q || fold(states[k]) === q,
    );
    if (uf) input.value = uf;
  });
  input.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      close();
      return;
    }
    if (e.key === "Enter" && active >= 0) {
      e.preventDefault();
      choose(list.children[active].dataset.uf);
      return;
    }
    if (!["ArrowDown", "ArrowUp"].includes(e.key)) return;
    if (list.hidden) showList();
    if (list.hidden) return;
    e.preventDefault();
    const n = list.children.length;
    highlight(
      active < 0
        ? e.key === "ArrowDown"
          ? 0
          : n - 1
        : (active + (e.key === "ArrowDown" ? 1 : -1) + n) % n,
    );
  });
  list.addEventListener("mousedown", (e) => e.preventDefault());
  list.addEventListener("click", (e) => {
    const option = e.target.closest("[data-uf]");
    if (option) choose(option.dataset.uf);
  });
  form.addEventListener("reset", close);
}
setupStates();

$("#saveSendra").onclick = async () => {
  const filter = selection();
  const count = $("#selected").textContent;
  const options = await api("sendra-options");
  show("Salvar na Sendra", `
    <p><strong>${count} leads selecionados</strong></p>
    <p>Todos os leads entram em Contatos, mesmo sem e-mail. Contatos existentes mantêm seus dados. Somente contatos com e-mail podem receber campanhas.</p>
    <label>Lista da Sendra
      <select id="crmList" style="width:100%">
        <option value="">Somente contatos</option>
        <option value="new">+ Criar lista agora</option>
      </select>
    </label>
    <input hidden id="crmName" maxlength="120" placeholder="Nome da nova lista" style="width:100%;margin-top:10px">
    <div class="row" style="margin-top:20px"><button data-action="close">Cancelar</button>
    <button class="primary ml-auto" id="crmSave">Salvar leads</button></div>`);
  const list = $("#crmList"), name = $("#crmName"), submit = $("#crmSave");
  options.lists.forEach(item => list.add(new Option(item.name, item.id)));
  list.onchange = () => {
    name.hidden = list.value !== "new";
    if (!name.hidden) name.focus();
  };
  submit.onclick = async () => {
    if (list.value === "new" && !name.value.trim()) return name.focus();
    submit.disabled = list.disabled = name.disabled = true;
    submit.textContent = "Salvando…";
    try {
      const r = await api("sendra-save", {filter, list:list.value, name:name.value});
      show("Leads salvos", `
        <p>Total no MapLeads · ${r.total}</p>
        <p>Novos contatos · ${r.created}</p><p>Contatos existentes · ${r.reused}</p>
        ${list.value ? "<p>Inclusões na lista da Sendra · "+r.added+"</p>" : ""}
        ${r.missing ? "<p>Contatos sem e-mail · "+r.missing+"</p>" : ""}
        ${r.archived ? "<p>Contatos arquivados mantidos · "+r.archived+"</p>" : ""}
        ${r.duplicates ? "<p>Duplicados evitados · "+r.duplicates+"</p>" : ""}
        <div class="row"><a target="_top" href="/s/contacts">Contatos</a>
        <a target="_top" href="/s/segments">Listas</a>
        <button class="primary ml-auto" data-action="close">Concluir</button></div>`);
      state.lists = (await api("init")).lists;
    } catch (err) {
      submit.disabled = list.disabled = name.disabled = false;
      submit.textContent = "Salvar leads";
      toast(err.message);
    }
  };
};
