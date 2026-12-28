const form = document.getElementById('blacklist-import');
const {file, header, kind} = form.elements;
const selectAll = form.querySelector('#all-columns');
const upload = form.querySelector('[value="import"]');
const samples = form.querySelector('.blacklist-samples');
const mapping = form.querySelector('#blacklist-mapping');
const statusText = form.querySelector('output');
const progress = form.querySelector('progress');
const download = form.querySelector('[value="download"]');
const dropZone = form.querySelector('.blacklist-drop');
const fileName = form.querySelector('#upload-filename');
const fileDetail = form.querySelector('#upload-detail');
const choose = dropZone.querySelector('.btn');
const preview = form.querySelector('[value="preview"]');
const formatBytes = value => {
    if (value < 1024) return value + ' B';
    if (value < 1048576) return (value / 1024).toFixed(1) + ' KB';
    return (value / 1048576).toFixed(1) + ' MB';
};

function resetPreview() {
    mapping.hidden = true;
    samples.replaceChildren();
    preview.hidden = true;
    statusText.textContent = '';
}

function syncSelection() {
    const fields = samples.querySelectorAll('input');
    const count = samples.querySelectorAll('input:checked').length;
    selectAll.checked = count === fields.length;
    selectAll.indeterminate = count > 0 && count < fields.length;
    upload.disabled = download.disabled = count === 0;
    form.querySelector('#selected-columns').textContent = count + (count === 1 ? ' column selected' : ' columns selected');
    for (const field of fields) field.closest('th').classList.toggle('selected', field.checked);
}

function syncType() {
    const domains = kind.value === 'domain';
    download.hidden = domains;
    form.querySelector('#column-title').textContent = domains ? 'Select domain columns' : 'Select email columns';
    syncSelection();
}

function previewFile(info) {
    const table = document.createElement('table');
    const headings = table.createTHead().insertRow();
    info.columns.forEach((name, i) => {
        const label = name || 'Column ' + (i + 1);
        const th = document.createElement('th');
        const choice = document.createElement('label');
        const checkbox = document.createElement('input');
        checkbox.type = 'checkbox';
        checkbox.name = 'column';
        checkbox.value = String(i);
        checkbox.checked = i === info.email || info.columns.length === 1 ||
            info.samples.some(row => /[^\s@]+@[^\s@]+\.[^\s@]+/.test(row[i] || ''));
        choice.append(checkbox, document.createTextNode(label));
        th.append(choice);
        headings.append(th);
    });
    const body = table.createTBody();
    for (const sample of info.samples) {
        const row = body.insertRow();
        for (const value of sample) row.insertCell().textContent = value;
    }
    samples.replaceChildren(table);
    kind.value = 'email';
    syncType();
    mapping.hidden = false;
    statusText.textContent = 'Check the selected columns before uploading.';
}

function showSelection() {
    resetPreview();
    const selected = file.files[0];
    header.checked = !/\.txt$/i.test(selected?.name || '');
    fileName.textContent = selected?.name || 'Drop your file here';
    fileDetail.textContent = 'CSV, TSV, TXT or JSON';
    if (selected) {
        fileDetail.textContent = selected.size >= 1048576
            ? (selected.size / 1048576).toFixed(1) + ' MB'
            : Math.ceil(selected.size / 1024) + ' KB';
    }
    choose.textContent = selected ? 'Change file' : 'Choose file';
    if (selected && !/\.(csv|tsv|txt|json)$/i.test(selected.name)) {
        file.value = '';
        statusText.textContent = 'Choose a CSV, TSV, TXT or JSON file.';
        return;
    }
    if (selected) submitFile('preview');
}

file.onchange = showSelection;
dropZone.ondragover = event => {
    event.preventDefault();
    event.dataTransfer.dropEffect = file.disabled ? 'none' : 'copy';
    if (!file.disabled) dropZone.classList.add('is-dragging');
};
dropZone.ondragleave = () => dropZone.classList.remove('is-dragging');
dropZone.ondrop = event => {
    event.preventDefault();
    dropZone.classList.remove('is-dragging');
    if (file.disabled) return;
    const files = event.dataTransfer.files;
    if (files.length !== 1) {
        statusText.textContent = 'Drop one file at a time.';
        return;
    }
    file.files = files;
    showSelection();
};
header.onchange = () => {
    resetPreview();
    if (file.files.length) submitFile('preview');
};
samples.onchange = syncSelection;
selectAll.onchange = () => {
    for (const input of samples.querySelectorAll('input')) input.checked = selectAll.checked;
    syncSelection();
};
kind.onchange = syncType;
form.onsubmit = event => {
    event.preventDefault();
    submitFile(event.submitter?.value || 'preview');
};

const summary = sessionStorage.getItem('blacklist-summary');
if (summary) {
    statusText.textContent = summary;
    sessionStorage.removeItem('blacklist-summary');
}

function updateProgress(event) {
    const count = event.processed.toLocaleString('en-US');
    if (event.stage === 'count') {
        progress.removeAttribute('value');
        statusText.textContent = 'Counting rows · ' + count + ' read';
        return;
    }
    const saving = event.stage === 'save';
    const label = saving ? 'Saving to blacklist' : 'Validating rows';
    progress.setAttribute('aria-label', label);
    progress.value = Math.floor(100 * event.processed / (event.total || 1));
    const detail = saving ? (event.processed === event.total ? ' · Committing changes…' : '') :
        ' · ' + event.unique.toLocaleString('en-US') + ' unique · ' + event.invalid.toLocaleString('en-US') + ' invalid';
    statusText.textContent = label + ' · ' + progress.value + '% · ' + count + ' / ' +
        event.total.toLocaleString('en-US') + detail;
}

function submitFile(action) {
    if (!file.files.length || file.disabled) return;
    if (action !== 'preview' && (mapping.hidden || upload.disabled)) return;
    const data = new FormData(form);
    data.set('action', action);
    data.set('mapping', 'selected');
    const xhr = new XMLHttpRequest();
    xhr.open('POST', form.action);
    const importing = action === 'import';
    xhr.responseType = action === 'download' ? 'blob' : 'text';
    if (importing) xhr.setRequestHeader('Accept', 'application/x-ndjson');
    const selectedFile = file.files[0];
    let offset = 0;
    let result;
    function readEvents() {
        const body = xhr.responseText;
        let end;
        while ((end = body.indexOf('\n', offset)) !== -1) {
            const event = JSON.parse(body.slice(offset, end));
            offset = end + 1;
            if (event.stage) updateProgress(event);
            else result = event;
        }
    }
    xhr.onprogress = () => {
        if (importing && xhr.status === 200) readEvents();
    };
    for (const fieldset of form.querySelectorAll('fieldset')) fieldset.disabled = true;
    progress.hidden = false;
    progress.setAttribute('aria-label', 'File upload');
    progress.value = 0;
    statusText.textContent = 'Uploading ' + selectedFile.name + ' · 0%';
    xhr.upload.onprogress = e => {
        if (e.lengthComputable) {
            progress.value = Math.floor(100 * e.loaded / e.total);
            statusText.textContent = 'Uploading ' + selectedFile.name + ' · ' + progress.value + '% · ' +
                formatBytes(e.loaded) + ' / ' + formatBytes(e.total);
        }
    };
    xhr.upload.onload = () => {
        progress.value = 100;
        statusText.textContent = 'Upload 100% · ' + (action === 'preview' ? 'Preparing columns…' :
            importing ? 'Starting validation…' : 'Extracting emails…');
    };
    xhr.onloadend = async () => {
        try {
            if (xhr.status === 413) throw Error('File exceeds the upload limit.');
            if (!xhr.status || !xhr.response) throw Error('Connection interrupted. Check the blacklist before retrying.');
            if (xhr.status === 200 && action === 'download') {
                const link = document.createElement('a');
                link.href = URL.createObjectURL(xhr.response);
                link.download = 'emails.csv';
                link.click();
                setTimeout(() => URL.revokeObjectURL(link.href), 10000);
                statusText.textContent = 'Emails extracted. The blacklist was not changed.';
                return;
            }
            if (importing && xhr.status === 200) {
                readEvents();
                if (!result) throw Error('Import interrupted. Check the blacklist before retrying.');
            } else {
                result = JSON.parse(action === 'download' ? await xhr.response.text() : xhr.responseText);
            }
            if (xhr.status !== 200 || result.message) throw Error(result.message || 'Upload failed.');
            if (action === 'preview') return previewFile(result);
            statusText.textContent = result.added + ' added · ' + result.duplicates + ' duplicates · ' + result.invalid + ' invalid';
            sessionStorage.setItem('blacklist-summary', statusText.textContent);
            location.assign(location.pathname);
        } catch (error) {
            if (action === 'preview') preview.hidden = false;
            statusText.textContent = error instanceof SyntaxError ? 'Could not process this file. Refresh and retry.' : error.message;
        } finally {
            progress.hidden = true;
            for (const fieldset of form.querySelectorAll('fieldset')) fieldset.disabled = false;
        }
    };
    xhr.send(data);
}
