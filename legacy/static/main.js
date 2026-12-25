// Initialize Map — Hybrid Satellite with labels
const map = L.map('map').setView([34.60, -106.80], 5);

// Layer 1: ESRI World Imagery (satellite base)
L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}', {
    attribution: 'Imagery &copy; Esri &mdash; Esri, Maxar, Earthstar Geographics',
    maxZoom: 19
}).addTo(map);

// Layer 2: ESRI World Transportation — streets, highways, roads
L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/Reference/World_Transportation/MapServer/tile/{z}/{y}/{x}', {
    attribution: 'Roads &copy; Esri',
    maxZoom: 19,
    opacity: 0.8
}).addTo(map);

// Layer 3: ESRI World Boundaries & Places — state/country borders + city/place labels
L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}', {
    attribution: 'Boundaries &copy; Esri',
    maxZoom: 19,
    opacity: 0.9
}).addTo(map);

// Chart Instance Tracking
let chartInstance = null;
let currentLayers = [];

const loader = document.getElementById('loader');
const loaderLabel = document.getElementById('loader-label');
const loaderProgressWrap = document.getElementById('loader-progress-wrap');
const loaderStep = document.getElementById('loader-step');
const loaderDetail = document.getElementById('loader-detail');

// Progress polling
let _progressPollId = null;

function showLoader(label = 'Running Lagrangian Particle Engine...') {
    loaderLabel.textContent = label;
    loaderProgressWrap.classList.add('hidden');
    loaderStep.textContent = '';
    loaderDetail.textContent = '';
    loader.classList.remove('hidden');
    startProgressPolling();
}

function hideLoader() {
    stopProgressPolling();
    loader.classList.add('hidden');
}

function startProgressPolling() {
    stopProgressPolling();
    _progressPollId = setInterval(async () => {
        try {
            const res = await fetch('/api/progress');
            const p = await res.json();
            if (p.active && p.total > 0) {
                loaderProgressWrap.classList.remove('hidden');
                loaderLabel.textContent = p.label;
                loaderStep.textContent = `${p.current} / ${p.total}`;
                loaderDetail.textContent = p.detail || '';
            } else {
                loaderProgressWrap.classList.add('hidden');
            }
        } catch(e) { /* backend busy, ignore */ }
    }, 500);
}

function stopProgressPolling() {
    if (_progressPollId !== null) {
        clearInterval(_progressPollId);
        _progressPollId = null;
    }
}

// Elements
const cfgMp = document.getElementById('cfg-mp');
const cfgD = document.getElementById('cfg-d');
const cfgStartTime = document.getElementById('cfg-start_time');
const cfgSimTime = document.getElementById('cfg-sim_time');
const cfgDt = document.getElementById('cfg-dt');
const cfgLat = document.getElementById('cfg-lat');
const cfgLon = document.getElementById('cfg-lon');
const cfgBracketCount = document.getElementById('cfg-bracket_count');
const cfgBracketStep = document.getElementById('cfg-bracket_step');

// Fetch Initial Config
async function loadConfig() {
    try {
        const res = await fetch('/api/config');
        const config = await res.json();
        
        cfgMp.value = config.balloon_properties.mp;
        cfgD.value = config.balloon_properties.d;
        cfgStartTime.value = config.simulation.start_time;
        cfgSimTime.value = config.simulation.sim_time;
        cfgDt.value = config.simulation.dt;
        cfgLat.value = config.simulation.start_coord.lat;
        cfgLon.value = config.simulation.start_coord.lon;
        if (config.simulation.bracket_count !== undefined) cfgBracketCount.value = config.simulation.bracket_count;
        if (config.simulation.bracket_step !== undefined) cfgBracketStep.value = config.simulation.bracket_step;
        
        map.setView([cfgLat.value, cfgLon.value], 7);
    } catch (err) {
        console.error("Failed to load config:", err);
    }
}

// Build Config Payload
function buildConfigUpdate() {
    return {
        balloon_properties: {
            mp: parseFloat(cfgMp.value),
            d: parseFloat(cfgD.value)
        },
        simulation: {
            start_time: cfgStartTime.value,
            sim_time: parseInt(cfgSimTime.value),
            dt: parseFloat(cfgDt.value),
            bracket_count: parseInt(cfgBracketCount.value),
            bracket_step: parseFloat(cfgBracketStep.value),
            start_coord: {
                lat: parseFloat(cfgLat.value),
                lon: parseFloat(cfgLon.value),
                timestamp: cfgStartTime.value
            }
        }
    };
}

// Save Config
document.getElementById('btnSave').addEventListener('click', async () => {
    try {
        const payload = buildConfigUpdate();
        await fetch('/api/config', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify(payload)
        });
        alert('Configuration saved to default.json successfully.');
    } catch(err) {
        alert('Failed to save config.');
    }
});

function clearMap() {
    currentLayers.forEach(l => map.removeLayer(l));
    currentLayers = [];
}

function plotResultsOnMap(simulations) {
    const colors = ['#ec4899', '#8b5cf6', '#3b82f6', '#10b981', '#f59e0b', '#ef4444'];
    
    let bounds = L.latLngBounds();

    simulations.forEach((sim, idx) => {
        const latLngs = sim.latitudes.map((lat, i) => [lat, sim.longitudes[i]]);
        
        const color = colors[idx % colors.length];
        const line = L.polyline(latLngs, { color: color, weight: 3, opacity: 0.8 }).addTo(map);
        
        // Add start and end markers
        const startMarker = L.circleMarker(latLngs[0], { color: '#ffffff', fillColor: color, fillOpacity: 1, radius: 5 }).addTo(map);
        const endMarker = L.circleMarker(latLngs[latLngs.length-1], { color: '#000000', fillColor: color, fillOpacity: 1, radius: 5 }).addTo(map);
        
        currentLayers.push(line, startMarker, endMarker);
        
        line.bindTooltip(`Simulation Mass: ${sim.mass.toFixed(2)} kg`);
        
        bounds.extend(line.getBounds());
    });
    
    if (simulations.length > 0) {
        map.fitBounds(bounds, { padding: [50, 50] });
    }
}

// Decimate an array to at most maxPts points (evenly spaced)
function decimate(arr, maxPts = 300) {
    if (arr.length <= maxPts) return arr;
    const step = Math.ceil(arr.length / maxPts);
    return arr.filter((_, i) => i % step === 0);
}

// ── Single simulation: Altitude + Ti + Tatm, decimated ──────────────────────
function updateChartSingle(simulations) {
    const ctx = document.getElementById('telemetryChart').getContext('2d');
    if (chartInstance) chartInstance.destroy();
    if (simulations.length === 0) return;

    const sim = simulations[0];
    const labels = decimate(sim.timestamps, 300)
        .map(ts => new Date(ts).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'}));

    const datasets = [
        {
            label: 'Altitude (m)',
            data: decimate(sim.altitudes, 300),
            borderColor: '#ec4899',
            backgroundColor: 'transparent',
            borderWidth: 2,
            pointRadius: 0,
            tension: 0.3,
            yAxisID: 'yAlt'
        },
        {
            label: 'T_i (K)',
            data: decimate(sim.T_i, 300),
            borderColor: '#f59e0b',
            backgroundColor: 'transparent',
            borderWidth: 1.5,
            pointRadius: 0,
            borderDash: [5, 4],
            tension: 0.3,
            yAxisID: 'yTemp'
        },
        {
            label: 'T_atm (K)',
            data: decimate(sim.T_atm, 300),
            borderColor: '#3b82f6',
            backgroundColor: 'transparent',
            borderWidth: 1.5,
            pointRadius: 0,
            borderDash: [2, 3],
            tension: 0.3,
            yAxisID: 'yTemp'
        }
    ];

    chartInstance = new Chart(ctx, {
        type: 'line',
        data: { labels, datasets },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            animation: false,
            interaction: { mode: 'index', intersect: false },
            color: '#cbd5e1',
            scales: {
                x: {
                    ticks: { color: '#94a3b8', maxTicksLimit: 8, font: { size: 10 } },
                    grid: { color: 'rgba(255,255,255,0.05)' },
                    title: { display: true, text: 'Time (UTC)', color: '#64748b', font: { size: 10 } }
                },
                yAlt: {
                    type: 'linear',
                    display: true,
                    position: 'left',
                    title: { display: true, text: 'Altitude (m)', color: '#ec4899', font: { size: 11 } },
                    ticks: { color: '#ec4899', font: { size: 10 } },
                    grid: { color: 'rgba(255,255,255,0.06)' }
                },
                yTemp: {
                    type: 'linear',
                    display: true,
                    position: 'right',
                    title: { display: true, text: 'Temperature (K)', color: '#f59e0b', font: { size: 11 } },
                    ticks: { color: '#f59e0b', font: { size: 10 } },
                    grid: { drawOnChartArea: false }
                }
            },
            plugins: {
                legend: { labels: { color: '#cbd5e1', boxWidth: 12, font: { size: 11 } } },
                tooltip: {
                    callbacks: {
                        label: c => c.dataset.yAxisID === 'yAlt'
                            ? `${c.dataset.label}: ${Math.round(c.parsed.y).toLocaleString()} m`
                            : `${c.dataset.label}: ${c.parsed.y.toFixed(1)} K`
                    }
                }
            }
        }
    });
}

// ── Batch / weekly: altitude profiles for all masses co-plotted ───────────────
function updateChartBatch(simulations) {
    const ctx = document.getElementById('telemetryChart').getContext('2d');
    
    if (chartInstance) {
        chartInstance.destroy();
    }
    
    if (simulations.length === 0) return;
    
    // Use the longest simulation's timestamps as the x-axis labels
    const longest = simulations.reduce((a, b) => a.timestamps.length >= b.timestamps.length ? a : b);
    const decStep = Math.ceil(longest.timestamps.length / 300);
    const labels = longest.timestamps
        .filter((_, i) => i % decStep === 0)
        .map(ts => new Date(ts).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'}));
    
    const colors = ['#ec4899', '#8b5cf6', '#3b82f6', '#10b981', '#f59e0b', '#ef4444', '#06b6d4'];
    
    const datasets = simulations.map((sim, idx) => ({
        label: `${sim.mass.toFixed(2)} kg`,
        data: decimate(sim.altitudes, 300),
        borderColor: colors[idx % colors.length],
        backgroundColor: 'transparent',
        borderWidth: 1.5,
        pointRadius: 0,
        tension: 0.3
    }));

    chartInstance = new Chart(ctx, {
        type: 'line',
        data: { labels, datasets },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            animation: false,
            interaction: { mode: 'index', intersect: false },
            color: '#cbd5e1',
            scales: {
                x: {
                    ticks: { color: '#94a3b8', maxTicksLimit: 8, font: { size: 10 } },
                    grid: { color: 'rgba(255,255,255,0.05)' },
                    title: { display: true, text: 'Time (UTC)', color: '#64748b', font: { size: 10 } }
                },
                y: {
                    type: 'linear',
                    display: true,
                    position: 'left',
                    title: { display: true, text: 'Altitude (m)', color: '#94a3b8', font: { size: 11 } },
                    ticks: { color: '#94a3b8', font: { size: 10 } },
                    grid: { color: 'rgba(255,255,255,0.06)' }
                }
            },
            plugins: {
                legend: {
                    labels: { color: '#cbd5e1', boxWidth: 12, font: { size: 11 } }
                },
                tooltip: {
                    callbacks: {
                        label: ctx => `${ctx.dataset.label}: ${Math.round(ctx.parsed.y).toLocaleString()} m`
                    }
                }
            }
        }
    });
}

// Run Single
document.getElementById('btnSimSingle').addEventListener('click', async () => {
    showLoader('Running single trajectory simulation...');
    clearMap();
    try {
        const payload = { config: buildConfigUpdate() };
        const res = await fetch('/api/simulate/single', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify(payload)
        });
        const d = await res.json();
        if(d.status === "success") {
            plotResultsOnMap(d.data);
            updateChartSingle(d.data);
        }
    } catch(err) {
        alert("Simulation failed. Check backend logs.");
    } finally {
        hideLoader();
    }
});

// Run Batch
document.getElementById('btnSimBatch').addEventListener('click', async () => {
    showLoader('Computing landing area (mass sweep)...');
    clearMap();
    try {
        const payload = { config: buildConfigUpdate() };
        const res = await fetch('/api/simulate/batch', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify(payload)
        });
        const d = await res.json();
        if(d.status === "success") {
            plotResultsOnMap(d.data);
            updateChartBatch(d.data);
        }
    } catch(err) {
        alert("Batch simulation failed. Check backend logs.");
    } finally {
        hideLoader();
    }
});

// Upload Historical
document.getElementById('btnUpload').addEventListener('click', async () => {
    const fileInput = document.getElementById('historicalUpload');
    if (!fileInput.files.length) {
        alert("Please select a CSV file first.");
        return;
    }
    
    showLoader('Loading historical track...');
    const formData = new FormData();
    formData.append("file", fileInput.files[0]);

    try {
        const res = await fetch('/api/upload_historical', {
            method: 'POST',
            body: formData
        });
        const d = await res.json();
        if(d.status === "success") {
            const data = d.data;
            const latLngs = data.map(pt => [pt.lat, pt.lon]);
            const overlayLine = L.polyline(latLngs, { color: '#ffffff', weight: 4, dashArray: '5, 10', opacity: 0.9 }).addTo(map);
            currentLayers.push(overlayLine);
            overlayLine.bindTooltip("Historical Overlay Track");
            map.fitBounds(overlayLine.getBounds(), { padding: [50, 50] });
        } else {
            alert(d.message || "Failed to load CSV.");
        }
    } catch (e) {
        alert("Upload error.");
    } finally {
        hideLoader();
    }
});

// Vault history fetching
async function loadVaultHistory() {
    const listContainer = document.getElementById('csv-vault-list');
    listContainer.innerHTML = '<p style="color:#94a3b8; font-size: 0.8rem;">Fetching files...</p>';
    try {
        const res = await fetch('/api/history');
        const d = await res.json();
        listContainer.innerHTML = '';
        if (d.status === "success" && d.files.length > 0) {
            d.files.forEach(f => {
                const item = document.createElement('div');
                item.className = 'vault-item';
                item.innerHTML = `
                    <a href="${f.url}" download="${f.name}">${f.name}</a>
                    <span>${(f.size / 1024).toFixed(1)} KB</span>
                `;
                listContainer.appendChild(item);
            });
        } else {
            listContainer.innerHTML = '<p style="color:#94a3b8; font-size: 0.8rem;">No CSV artifacts found.</p>';
        }
    } catch (e) {
        listContainer.innerHTML = '<p style="color:#ef4444; font-size: 0.8rem;">Error loading history.</p>';
    }
}

// Tab Switching
document.querySelectorAll('.tab-btn').forEach(btn => {
    btn.addEventListener('click', (e) => {
        document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
        document.querySelectorAll('.tab-content').forEach(c => c.classList.add('hidden'));
        
        const targetId = e.target.getAttribute('data-tab');
        e.target.classList.add('active');
        document.getElementById(targetId).classList.remove('hidden');
        
        if (targetId === 'tab-vault') {
            loadVaultHistory();
        }
    });
});

let weeklyDataStorage = [];

// Weekly Simulation Outlook
document.getElementById('btnSimWeekly').addEventListener('click', async () => {
    showLoader('Computing 7-Day Trajectory Outlook...');
    clearMap();
    try {
        const payload = { config: buildConfigUpdate() };
        const res = await fetch('/api/simulate/weekly', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify(payload)
        });
        const d = await res.json();
        if(d.status === "success") {
            weeklyDataStorage = d.data;
            const container = document.getElementById('weekly-days-container');
            container.innerHTML = '';
            
            weeklyDataStorage.forEach((dayData, index) => {
                const btn = document.createElement('button');
                btn.className = 'weekly-day-btn';
                btn.innerHTML = `<strong>Day ${dayData.day} Outlook</strong> <br/><span style="font-size:0.75rem; color:#94a3b8;">Starts: ${dayData.start_time}</span>`;
                btn.addEventListener('click', () => {
                    clearMap();
                    plotResultsOnMap(dayData.simulations);
                    updateChartBatch(dayData.simulations);
                });
                container.appendChild(btn);
            });
            
            // Switch to weekly tab automatically
            document.getElementById('tabWeeklyBtn').click();
            alert(`Computed ${weeklyDataStorage.length} consecutive days.`);
        } else {
             alert(`Outlook computation stopped: ${d.message}`);
        }
    } catch(err) {
        alert("Weekly simulation stopped early or failed bounds. Check backend logs.");
    } finally {
        hideLoader();
    }
});

// Init
window.onload = loadConfig;

// DODS Downloader
document.getElementById('btnDownloadForecast').addEventListener('click', async () => {
    const latR = document.getElementById('cfg-lat_range').value;
    const lonR = document.getElementById('cfg-lon_range').value;
    const dDays = document.getElementById('cfg-download_days').value;
    const resDiv = document.getElementById('dods-result');
    
    // Auto-update config payload first
    const payload = buildConfigUpdate();
    payload.netcdf_gfs = {
        lat_range: parseFloat(latR),
        lon_range: parseFloat(lonR),
        download_days: parseFloat(dDays)
    };
    
    showLoader('Fetching NOAA GFS Forecast...');
    resDiv.innerText = "Connecting to NOAA Servers... (this may take 10-60 seconds)";
    resDiv.style.color = "#f59e0b";
    
    try {
        const res = await fetch('/api/forecast/download', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({config: payload})
        });
        const d = await res.json();
        
        if (d.status === "success") {
            resDiv.style.color = "#10b981";
            resDiv.innerText = `Success! File saved to: ${d.file}`;
            alert(`NOAA Download Complete!\nSaved to: ${d.file}\nYour configuration has automatically been updated to use this new file.`);
        } else {
            resDiv.style.color = "#ef4444";
            resDiv.innerText = `Failed: ${d.message}`;
            alert(`Download Failed: ${d.message}`);
        }
    } catch (e) {
        resDiv.style.color = "#ef4444";
        resDiv.innerText = "Connection error while speaking to backend.";
    } finally {
        hideLoader();
    }
});
