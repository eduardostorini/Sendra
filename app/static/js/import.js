const importer = document.querySelector('#importer');
const uploadForm = importer.querySelector('#upload');
const mappingForm = importer.querySelector('#mapping');
const fileInput = uploadForm.elements.file;
const panel = importer.querySelector('#progress');
const bar = panel.querySelector('progress');
const errorBox = importer.querySelector('#import-error');
const token = uploadForm.elements.csrf_token.value;
const number = value => value.toLocaleString('en-US');

const typeHelp = {
    keep: 'Keep the status of existing contacts. New contacts start with an unknown subscription status.',
    subscribed: 'Only new contacts with permission to receive email should be subscribed. Existing contacts keep their status.',
    unsubscribed: 'Opt out new and matching contacts from email. Blocked contacts stay blocked.',
    blocked: 'Block new and matching contacts. Previous opt-outs are preserved.',
    bounced: 'Mark email as Bounced for new and matching contacts. Their subscription preference stays unchanged.'
};

function syncAudience(form) {
    const name = form.elements.new_segment;
    const create = form.elements.segment_id.value === 'new';
    name.closest('label').hidden = !create;
    name.disabled = !create;
    name.required = create;
    form.querySelector('[data-type-help]').textContent = typeHelp[form.elements.contact_type.value];
}

for (const form of [uploadForm, mappingForm]) {
    form.elements.segment_id.onchange = () => syncAudience(form);
    form.elements.contact_type.onchange = () => syncAudience(form);
    syncAudience(form);
}

function stage(index) {
    uploadForm.hidden = index !== 0;
    mappingForm.hidden = index !== 1;
    panel.hidden = index < 2;
    document.querySelectorAll('.import-steps div').forEach((step, i) => {
        step.classList.toggle('active', i === index);
    });
    errorBox.hidden = true;
}

function showError(message) {
    errorBox.textContent = message;
    errorBox.hidden = false;
}

function progress(label, percent, detail) {
    panel.querySelector('b').textContent = label;
    panel.querySelector('strong').textContent = percent == null ? '' : percent + '%';
    if (percent == null) bar.removeAttribute('value');
    else bar.value = percent;
    panel.querySelector('p').textContent = detail;
}

async function monitor(url) {
    stage(2);
    try {
        const response = await fetch(url, {cache: 'no-store'});
        if (!response.ok) throw new Error();
        const job = await response.json();
        const done = ['Completed', 'Failed', 'Cancelled'].includes(job.status);
        const percent = job.total ? Math.floor(job.processed * 100 / job.total) : null;
        if (done) stage(3);
        const label = job.status === 'Pending' ? 'Waiting for worker' : job.status;
        progress(label + ' · ' + job.name, percent, job.message ||
            (job.total ? number(job.processed) + ' / ' + number(job.total) + ' processed · ' +
             number(job.added) + ' added · ' + number(job.duplicates) + ' duplicates · ' +
             number(job.invalid) + ' invalid · ' + number(job.blacklisted || 0) + ' avoided by blacklist' : 'Counting rows…'));
        const summary = document.querySelector('#audience-summary');
        summary.hidden = false;
        summary.textContent = 'Contact type: ' + (job.contact_type === 'keep' ? 'Keep existing' : job.contact_type) +
            ' · ' + number(job.updated || 0) + ' updated · ' + number(job.linked || 0) + ' linked to segment';
        panel.querySelector('a:last-child').hidden = !done;
        if (!done) setTimeout(() => monitor(url), 800);
    } catch {
        showError('Connection interrupted. Retrying in 3 seconds…');
        setTimeout(() => monitor(url), 3000);
    }
}

function mapColumns(info) {
    const body = mappingForm.querySelector('tbody');
    body.replaceChildren();
    mappingForm.action = info.url;
    const options = info.options || {};
    const destination = mappingForm.elements;
    destination.segment_id.value = options.new_segment ? 'new' : (info.segment_id || uploadForm.elements.segment_id.value);
    destination.new_segment.value = options.new_segment || '';
    destination.contact_type.value = options.contact_type || 'keep';
    syncAudience(mappingForm);
    importer.querySelector('#filename').textContent = info.name || fileInput.files[0].name;
    info.columns.forEach((name, i) => {
        const row = body.insertRow();
        row.insertCell().textContent = (i + 1) + ' · ' + (name || 'Untitled');
        row.insertCell().textContent = info.samples.map(sample => sample[i]).filter(Boolean).join(' · ') || '—';
        const select = document.createElement('select');
        select.name = 'field';
        select.setAttribute('aria-label', 'Column ' + (i + 1) + ' ' + name);
        select.add(new Option('Ignore column', ''));
        for (const key of info.fields) {
            const label = info.labels?.[key] || key.replaceAll('_', ' ').replace(/\b\w/g, letter => letter.toUpperCase());
            select.add(new Option(label, key));
        }
        select.value = info.suggestions[i];
        row.insertCell().append(select);
    });
    stage(1);
}

function pick() {
    const file = fileInput.files[0];
    uploadForm.querySelector('button').disabled = !file;
    uploadForm.querySelector('h2').textContent = file ? file.name : 'Drop your contact file here';
}
fileInput.onchange = pick;
const zone = uploadForm.querySelector('.dropzone');
zone.ondragover = event => event.preventDefault();
zone.ondrop = event => {
    event.preventDefault();
    fileInput.files = event.dataTransfer.files;
    pick();
};

uploadForm.onsubmit = event => {
    event.preventDefault();
    const data = new FormData(uploadForm);
    if (!document.querySelector('#header').checked) data.set('header', 'no');
    const xhr = new XMLHttpRequest();
    xhr.open('POST', uploadForm.action);
    xhr.responseType = 'json';
    stage(2);
    progress('Uploading', 0, fileInput.files[0].name);
    xhr.upload.onprogress = e => {
        if (e.lengthComputable) progress('Uploading', Math.floor(100 * e.loaded / e.total), fileInput.files[0].name);
    };
    xhr.onloadend = () => {
        if (xhr.status === 200) return mapColumns(xhr.response);
        if (xhr.status === 202) return monitor(xhr.response.url);
        stage(0);
        showError(xhr.response?.message || 'Upload failed. Check the file size and try again.');
    };
    xhr.send(data);
};

async function confirmMapping(cancel) {
    const data = new FormData(mappingForm);
    data.set('csrf_token', token);
    if (cancel) data.set('cancel', 'yes');
    const buttons = mappingForm.querySelectorAll('button');
    buttons.forEach(button => button.disabled = true);
    try {
        const response = await fetch(mappingForm.action, {method: 'POST', body: data});
        const result = await response.json();
        if (!response.ok) return showError(result.message);
        if (cancel) return location.replace(uploadForm.action);
        monitor(result.url);
    } catch {
        showError('Could not confirm the import. Reload to check progress.');
    } finally {
        buttons.forEach(button => button.disabled = false);
    }
}
mappingForm.onsubmit = event => {
    event.preventDefault();
    confirmMapping(false);
};
document.querySelector('#cancel').onclick = () => confirmMapping(true);
async function resume() {
    if (importer.dataset.preview) {
        stage(2);
        progress('Loading columns', null, '');
        try {
            const response = await fetch(importer.dataset.preview);
            const info = await response.json();
            if (response.status === 202) return monitor(info.url);
            if (response.ok) return mapColumns(info);
            stage(0);
            showError(info.message);
        } catch {
            stage(0);
            showError('Could not load columns. Try uploading the file again.');
        }
    } else if (importer.dataset.status) {
        monitor(importer.dataset.status);
    } else {
        stage(0);
    }
}
if (importer.dataset.preview || importer.dataset.status) {
    resume();
} else {
    window.addEventListener('pageshow', event => {
        if (event.persisted) return location.reload();
        fileInput.value = '';
        pick();
    });
    stage(0);
}
