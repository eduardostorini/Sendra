(() => {
    'use strict';
    const script = document.currentScript;
    if (!script || navigator.globalPrivacyControl || navigator.doNotTrack === '1') return;
    const endpoint = new URL(script.src);
    // GTM's injectScript API takes a URL, without custom attributes.
    const site = script.dataset.site || endpoint.searchParams.get('site');
    if (!/^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/i.test(site)) return;
    if (window.top === window && endpoint.origin === location.origin && location.pathname.startsWith('/s/')) return;
    endpoint.pathname = endpoint.pathname.replace(/\/static\/js\/website-monitor\.js$/, '/website/' + site + '/view');
    endpoint.search = '';
    const storageKey = 'sendra:' + site;
    if (window[storageKey]) return;
    window[storageKey] = true;
    function uuid() {
        return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, c => {
            const byte = crypto.getRandomValues(new Uint8Array(1))[0];
            return (c === 'x' ? byte & 15 : (byte & 3) | 8).toString(16);
        });
    }
    let visitor = uuid();
    try {
        const saved = JSON.parse(localStorage.getItem(storageKey));
        if (saved?.expires > Date.now()) visitor = saved.id;
        else localStorage.setItem(storageKey, JSON.stringify({id:visitor, expires:Date.now()+90*86400000}));
    } catch { /* Storage may be unavailable in private browsing. */ }

    // Only share the browser key with embedded Sendra forms on this installation.
    function connect(frame) {
        const url = new URL(frame.src, document.baseURI);
        if (url.origin === endpoint.origin && /\/f\/[a-f0-9-]{36}$/.test(url.pathname)) {
            frame.contentWindow?.postMessage({type:'sendra:visitor', site, visitor}, endpoint.origin);
        }
    }
    window.addEventListener('message', event => {
        if (event.origin !== endpoint.origin || event.data?.type !== 'sendra:form-ready') return;
        for (const frame of document.querySelectorAll('iframe[src]')) {
            if (frame.contentWindow === event.source) connect(frame);
        }
    });
    document.querySelectorAll('iframe[src]').forEach(connect);

    const ua = navigator.userAgent;
    const browser = /Edg\//.test(ua) ? 'Edge' : /Firefox|FxiOS/.test(ua) ? 'Firefox' :
        /OPR\//.test(ua) ? 'Opera' : /Chrome|CriOS/.test(ua) ? 'Chrome' : /Safari/.test(ua) ? 'Safari' : 'Other';
    const os = /iPhone|iPad|iPod/.test(ua) ? 'iOS' : /Android/.test(ua) ? 'Android' :
        /Windows/.test(ua) ? 'Windows' : /Mac OS/.test(ua) ? 'macOS' : /Linux/.test(ua) ? 'Linux' : 'Other';
    const device = /iPad|Tablet|Android(?!.*Mobile)/.test(ua) ? 'Tablet' : /Mobile/.test(ua) ? 'Mobile' : 'Desktop';
    function safeURL(value) {
        if (!value) return '';
        const url = new URL(value);
        if (!['http:', 'https:'].includes(url.protocol)) return '';
        return url.origin + url.pathname.split('/').map(part =>
            /@|%40|[a-z0-9_-]{40,}/i.test(part) ? '[redacted]' : part).join('/');
    }
    let id, current, previous = safeURL(document.referrer);
    function send(event, details = {}) {
        fetch(endpoint, {method:'POST', mode:'no-cors', credentials:'omit', referrerPolicy:'strict-origin',
            keepalive:true, body:JSON.stringify({event, visitor, id, url:current, visible:!document.hidden, ...details})
        }).catch(() => {});
    }
    function view() {
        current = safeURL(location.href);
        id = uuid();
        const query = new URLSearchParams(location.search);
        const campaign = key => (query.get('utm_' + key) || '').slice(0,120);
        send('view', {title:document.title.slice(0,300), referrer:previous, browser, os, device,
            screen:screen.width + ' × ' + screen.height, language:navigator.language,
            timezone:Intl.DateTimeFormat().resolvedOptions().timeZone,
            source:campaign('source'), medium:campaign('medium'), campaign:campaign('campaign')});
        previous = current;
    }
    view();
    function checkPage() {
        if (safeURL(location.href) !== current) view();
    }
    for (const method of ['pushState','replaceState']) {
        const original = history[method];
        history[method] = function (...args) {
            const result = original.apply(this, args);
            setTimeout(checkPage, 0);
            return result;
        };
    }
    window.addEventListener('popstate', () => setTimeout(checkPage, 0));
    window.addEventListener('pageshow', event => { if (event.persisted) view(); });
    document.addEventListener('visibilitychange', () => send('pulse'));
    setInterval(() => {
        if (document.hidden) return;
        if (safeURL(location.href) !== current) view();
        else send('pulse');
    }, 15000);
})();
