function syncCampaignFields() {
  const typeField = document.querySelector('[name="campaign_type"]');
  const templateFields = document.querySelectorAll('[data-template-field]');
  const messageField = document.querySelector('[name="message"]');

  if (!typeField) {
    return;
  }

  const isTemplate = typeField.value === 'template';
  templateFields.forEach((field) => {
    field.hidden = !isTemplate;
  });

  if (messageField) {
    messageField.required = !isTemplate;
  }
}

document.addEventListener('DOMContentLoaded', () => {
  syncCampaignFields();
  setupDeviceDelete();
  const typeField = document.querySelector('[name="campaign_type"]');
  if (typeField) {
    typeField.addEventListener('change', syncCampaignFields);
  }

  if (document.body.dataset.autoRefresh === 'device') {
    startDeviceStatusPolling();
  }
  if (document.body.dataset.autoRefresh === 'messages' || document.body.dataset.autoRefresh === 'property') {
    startMessagesPolling();
    setupChatCompose();
    setupAttachmentLabels();
    setupConversationDelete();
    if (document.body.dataset.autoRefresh === 'messages') {
      setupNewChat();
    }
    setupConversationNavigation();
    setupVoiceRecording();
    setupChatSearch();
    setupAttachTrigger();
    setupEmojiPicker();
    setupImageModal();
  }
});

function setupDeviceDelete() {
  document.addEventListener('submit', (event) => {
    const form = event.target;
    if (!form || !form.matches || !form.matches('form[action="/device/accounts/delete"]')) {
      return;
    }
    if (!window.confirm('Eliminar este dispositivo del panel?')) {
      event.preventDefault();
    }
  });
}

const DEVICE_LABELS = {
  open: 'Activo',
  qr: 'Esperando escaneo',
  starting: 'Iniciando',
  logged_out: 'Sesion cerrada',
  closed: 'Desconectado',
  restarting: 'Reiniciando',
  bridge_offline: 'Puente apagado',
  stopped: 'Detenido',
  pairing_code: 'Codigo generado'
};

function textOrFallback(value, fallback) {
  return value === undefined || value === null || value === '' ? fallback : String(value);
}

function setText(id, value) {
  const element = document.getElementById(id);
  if (element) {
    element.textContent = value;
  }
}

async function fetchWithTimeout(url, options = {}, timeoutMs = 10000) {
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(url, { ...options, signal: controller.signal });
  } finally {
    window.clearTimeout(timer);
  }
}

function scrollChatToBottom() {
  const thread = document.querySelector('.chat-thread');
  if (!thread) {
    return;
  }
  thread.scrollTop = thread.scrollHeight;
}

function setupImageModal() {
  const modal = document.getElementById('image-modal');
  if (!modal) {
    return;
  }
  const image = modal.querySelector('img');
  const closeModal = () => {
    modal.hidden = true;
    modal.setAttribute('aria-hidden', 'true');
    if (image) {
      image.removeAttribute('src');
      image.removeAttribute('alt');
    }
  };
  const openModal = (src, alt) => {
    if (!src || !image) {
      return;
    }
    image.src = src;
    image.alt = alt || 'Vista previa';
    modal.hidden = false;
    modal.setAttribute('aria-hidden', 'false');
  };

  document.addEventListener('click', (event) => {
    const trigger = event.target.closest('[data-image-modal]');
    if (trigger) {
      const src = trigger.getAttribute('data-image-src') || trigger.getAttribute('href');
      const alt = trigger.getAttribute('data-image-alt') || '';
      event.preventDefault();
      openModal(src, alt);
      return;
    }
    if (event.target.closest('[data-image-modal-close]') || event.target === modal) {
      closeModal();
    }
  });

  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && !modal.hidden) {
      closeModal();
    }
  });
}

function renderQrPanel(status) {
  const panel = document.getElementById('device-qr-panel');
  if (!panel) {
    return;
  }

  if (status.qrDataUrl) {
    const current = panel.querySelector('img');
    if (current && current.src === status.qrDataUrl) {
      return;
    }
    panel.innerHTML = `<div class="qr-wrap"><img src="${status.qrDataUrl}" alt="QR para vincular WhatsApp"></div>`;
    return;
  }

  const connection = status.connection || 'unknown';
  if (connection === 'open') {
    panel.innerHTML = '<div class="empty">WhatsApp conectado. Ya puedes enviar y recibir mensajes.</div>';
  } else if (connection === 'bridge_offline') {
    panel.innerHTML = '<div class="empty">El puente WhatsApp Web no esta iniciado.</div>';
  } else {
    panel.innerHTML = '<div class="empty">Pulsa Iniciar QR o Nuevo QR.</div>';
  }
}

function renderDeviceStatus(status) {
  const connection = status.connection || 'unknown';
  const label = DEVICE_LABELS[connection] || connection;
  const badge = document.getElementById('device-status-badge');
  if (badge) {
    badge.className = `status ${connection === 'open' ? 'open' : connection}`;
    badge.textContent = label;
  }

  const profile = status.profile || {};
  const rawProfile = status.me || {};
  const name = textOrFallback(profile.name || rawProfile.name, 'Sin nombre');
  const phone = textOrFallback(profile.phone || profile.id || rawProfile.id, 'Pendiente');
  const profileId = textOrFallback(profile.id || rawProfile.id, 'Pendiente');

  setText('device-profile-avatar', (name || phone || 'W').slice(0, 1).toUpperCase());
  setText('device-profile-name', name);
  setText('device-profile-phone', phone);
  setText('device-state-text', label);
  setText('device-active-text', connection === 'open' ? 'Si, listo para enviar y recibir' : 'No');
  setText('device-profile-id', profileId);
  setText('device-connected-at', textOrFallback(status.lastConnectedAt, 'Pendiente'));
  setText('device-changed-at', textOrFallback(status.lastStateAt, 'Pendiente'));
  setText('device-last-error', textOrFallback(status.lastError, 'Sin errores recientes'));
  renderPairingCode(status);
  renderQrPanel(status);
}

function renderPairingCode(status) {
  const existing = document.getElementById('device-pairing-code-box');
  if (!status.pairingCode) {
    if (existing) {
      existing.remove();
    }
    return;
  }

  const html = `<span>Codigo para ${status.pairingPhone || ''}</span><strong>${status.pairingCode}</strong>`;
  if (existing) {
    existing.innerHTML = html;
    return;
  }

  const form = document.querySelector('.pairing-form');
  if (form) {
    const box = document.createElement('div');
    box.id = 'device-pairing-code-box';
    box.className = 'pairing-code-box';
    box.innerHTML = html;
    form.insertAdjacentElement('afterend', box);
  }
}

async function refreshDeviceStatus() {
  try {
    const response = await fetchWithTimeout(`/api/device/status${window.location.search}`, { cache: 'no-store' }, 8000);
    if (!response.ok) {
      return;
    }
    const status = await response.json();
    renderDeviceStatus(status);
  } catch {
    renderDeviceStatus({ connection: 'bridge_offline' });
  }
}

function startDeviceStatusPolling() {
  refreshDeviceStatus();
  window.setInterval(refreshDeviceStatus, 5000);
}

let messagesRefreshing = false;
let lastMessagesHtml = '';
let attachmentPreviewUrl = '';
let clearComposeAfterSend = false;
function currentRefreshMode() {
  return document.body.dataset.autoRefresh || '';
}

function currentConversationKey() {
  const params = new URLSearchParams(window.location.search);
  if (currentRefreshMode() === 'property') {
    return `${params.get('account_id') || '1'}:${params.get('role') || ''}:${params.get('session_id') || ''}:${params.get('operator_id') || ''}`;
  }
  return `${params.get('account_id') || '1'}:${params.get('phone') || ''}`;
}

function partialEndpoint() {
  return currentRefreshMode() === 'property'
    ? `/api/property/partial${window.location.search}`
    : `/api/messages/partial${window.location.search}`;
}

let selectedConversationKey = currentConversationKey();
let hasRenderedMessagesOnce = false;
let voiceRecorder = null;
let voiceChunks = [];
let voiceRecordingTimer = null;
let voiceRecordingStartedAt = 0;
let voiceRecordingStopPromise = null;
let voiceRecordingStopResolve = null;
let voiceRecordingForm = null;
let voiceRecordingButton = null;

const CHAT_EMOJIS = [
  '😀', '😃', '😄', '😁', '😆', '😂', '🤣', '😊',
  '😍', '😘', '😎', '🤔', '😢', '😭', '😡', '🥳',
  '👍', '👎', '👌', '👏', '🙏', '💪', '🤝', '🙌',
  '❤️', '💙', '💚', '💛', '🔥', '✨', '⭐', '✅',
  '❌', '⚠️', '📌', '📎', '📄', '📷', '🎵', '🎉'
];

function isVoiceRecording() {
  return voiceRecorder && voiceRecorder.state === 'recording';
}

async function refreshMessagesPartial(options = {}) {
  const compose = document.querySelector('.chat-compose textarea');
  const attachment = document.querySelector('.chat-compose input[type="file"]');
  const hasAttachment = attachment && attachment.files && attachment.files.length > 0;
  if (hasAttachment || isVoiceRecording()) {
    return;
  }
  const content = document.getElementById('page-content');
  if (!content || messagesRefreshing) {
    return;
  }
  const typedText = compose ? compose.value : '';
  const shouldRestoreText = typedText.trim() !== '' && !clearComposeAfterSend && !options.clearCompose;
  const active = document.activeElement;
  const wasComposing = active && active.closest && active.closest('.chat-compose');
  const selectionStart = compose ? compose.selectionStart : 0;
  const selectionEnd = compose ? compose.selectionEnd : 0;
  const threadBefore = document.querySelector('.chat-thread');
  const wasNearBottom = threadBefore
    ? threadBefore.scrollHeight - threadBefore.scrollTop - threadBefore.clientHeight < 140
    : true;
  const nextConversationKey = currentConversationKey();
  const conversationChanged =
    options.forceScroll ||
    nextConversationKey !== selectedConversationKey ||
    !hasRenderedMessagesOnce;
  messagesRefreshing = true;
  try {
    const response = await fetchWithTimeout(partialEndpoint(), { cache: 'no-store' }, 10000);
    if (!response.ok) {
      return;
    }
    const html = await response.text();
    if (html === lastMessagesHtml) {
      return;
    }
    lastMessagesHtml = html;
    selectedConversationKey = nextConversationKey;
    hasRenderedMessagesOnce = true;
    const previousOverflowAnchor = content.style.overflowAnchor;
    const previousMinHeight = content.style.minHeight;
    if (conversationChanged || options.clearCompose || wasNearBottom) {
      content.style.overflowAnchor = 'none';
      content.style.minHeight = `${content.offsetHeight}px`;
    }
    content.innerHTML = html;
    const newCompose = document.querySelector('.chat-compose textarea');
    if (newCompose) {
      if (shouldRestoreText) {
        newCompose.value = typedText;
      } else if (options.clearCompose || clearComposeAfterSend) {
        newCompose.value = '';
      }
      if (wasComposing && shouldRestoreText) {
        newCompose.focus();
        newCompose.setSelectionRange(selectionStart, selectionEnd);
      }
    }
    if (conversationChanged || options.clearCompose || wasNearBottom) {
      scrollChatToBottom();
      requestAnimationFrame(() => {
        scrollChatToBottom();
        content.style.minHeight = previousMinHeight;
        content.style.overflowAnchor = previousOverflowAnchor;
      });
    }
  } catch {
    // Keep the current conversation visible if the local server is busy.
  } finally {
    if (options.clearCompose) {
      clearComposeAfterSend = false;
    }
    messagesRefreshing = false;
  }
}

function startMessagesPolling() {
  refreshMessagesPartial({ force: true });
  window.setInterval(() => {
    if (!document.hidden) {
      refreshMessagesPartial();
    }
  }, 2000);
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) {
      refreshMessagesPartial({ force: true });
    }
  });
  window.addEventListener('focus', () => refreshMessagesPartial({ force: true }));
}

function setupChatCompose() {
  document.addEventListener('submit', async (event) => {
    const form = event.target;
    if (!form || !form.classList || !form.classList.contains('chat-compose')) {
      return;
    }
    event.preventDefault();
    const button = form.querySelector('button[type="submit"]');
    const originalText = button ? button.textContent : '';
    if (button) {
      button.disabled = true;
      button.textContent = '...';
    }
    try {
      if (isVoiceRecording()) {
        const attached = await stopActiveVoiceRecording();
        if (!attached) {
          throw new Error('voice attachment failed');
        }
      }
      const response = await fetch(form.action, {
        method: 'POST',
        body: new FormData(form),
        redirect: 'follow'
      });
      if (response.url) {
        const nextUrl = new URL(response.url);
        if (nextUrl.search) {
          window.history.replaceState({}, '', `${window.location.pathname}${nextUrl.search}`);
        }
      }
      form.reset();
      updateAttachmentLabel(form);
      clearAttachmentPreview(form);
      clearComposeAfterSend = true;
      document.querySelectorAll('.chat-compose textarea').forEach((textarea) => {
        textarea.value = '';
      });
      await refreshMessagesPartial({ force: true, clearCompose: true });
      scrollChatToBottom();
    } catch {
      if (button) {
        button.textContent = 'Error';
      }
      return;
    } finally {
      if (button) {
        button.disabled = false;
        button.textContent = originalText || '>';
      }
    }
  });
}

function updateAttachmentLabel(form) {
  const fileInput = form.querySelector('input[type="file"][name="attachment"]');
  const label = form.querySelector('[data-attach-label]');
  if (!fileInput) {
    return;
  }
  const file = fileInput.files && fileInput.files[0];
  if (label) {
    label.textContent = file ? file.name : 'Adjuntar';
    label.title = file ? file.name : 'Adjuntar archivo';
  }
}

function formatFileSize(bytes) {
  if (!bytes) {
    return '0 KB';
  }
  if (bytes < 1024 * 1024) {
    return `${Math.ceil(bytes / 1024)} KB`;
  }
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function clearAttachmentPreview(form) {
  if (attachmentPreviewUrl) {
    URL.revokeObjectURL(attachmentPreviewUrl);
    attachmentPreviewUrl = '';
  }
  const preview = form.querySelector('[data-attachment-preview]');
  const input = form.querySelector('input[type="file"][name="attachment"]');
  if (input) {
    input.value = '';
  }
  if (preview) {
    preview.hidden = true;
    preview.innerHTML = '';
  }
  updateAttachmentLabel(form);
}

function ensureAttachmentPreview(form) {
  let preview = form.querySelector('[data-attachment-preview]');
  if (preview) {
    return preview;
  }
  preview = document.createElement('div');
  preview.className = 'attachment-preview';
  preview.dataset.attachmentPreview = '';
  preview.hidden = true;
  const textarea = form.querySelector('textarea');
  if (textarea) {
    textarea.insertAdjacentElement('beforebegin', preview);
  } else {
    form.insertAdjacentElement('afterbegin', preview);
  }
  return preview;
}

function renderAttachmentPreview(form) {
  const input = form.querySelector('input[type="file"][name="attachment"]');
  if (!input) {
    return;
  }
  const preview = ensureAttachmentPreview(form);
  if (attachmentPreviewUrl) {
    URL.revokeObjectURL(attachmentPreviewUrl);
    attachmentPreviewUrl = '';
  }
  const file = input.files && input.files[0];
  if (!file) {
    clearAttachmentPreview(form);
    return;
  }

  const safeName = file.name.replace(/[&<>"']/g, (char) => ({
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    '"': '&quot;',
    "'": '&#39;'
  }[char]));
  const details = `${file.type || 'archivo'} - ${formatFileSize(file.size)}`;
  attachmentPreviewUrl = URL.createObjectURL(file);
  let mediaHtml = '<div class="attachment-file-icon">A</div>';
  if (file.type.startsWith('image/')) {
    mediaHtml = `<img src="${attachmentPreviewUrl}" alt="${safeName}">`;
  } else if (file.type.startsWith('video/')) {
    mediaHtml = `<video src="${attachmentPreviewUrl}" muted controls></video>`;
  } else if (file.type.startsWith('audio/')) {
    mediaHtml = `<div class="attachment-file-icon">Audio</div><audio src="${attachmentPreviewUrl}" controls></audio>`;
  }
  preview.innerHTML = `
    <div class="attachment-preview-main">
      ${mediaHtml}
      <div>
        <strong>${safeName}</strong>
        <span>${details}</span>
      </div>
    </div>
    <button type="button" data-remove-attachment>Quitar</button>
  `;
  preview.hidden = false;
}

function setupAttachmentLabels() {
  document.addEventListener('change', (event) => {
    const input = event.target;
    if (!input || input.type !== 'file' || input.name !== 'attachment') {
      return;
    }
    const form = input.closest('.chat-compose');
    if (form) {
      updateAttachmentLabel(form);
      renderAttachmentPreview(form);
    }
  });
  document.addEventListener('click', (event) => {
    const button = event.target.closest('[data-remove-attachment]');
    if (!button) {
      return;
    }
    const form = button.closest('.chat-compose');
    if (form) {
      clearAttachmentPreview(form);
    }
  });
}

function setupConversationDelete() {
  document.addEventListener('submit', async (event) => {
    const form = event.target;
    if (!form || !form.classList || !form.classList.contains('conversation-delete-form')) {
      return;
    }
    event.preventDefault();
    const confirmed = window.confirm('Eliminar este chat del panel?');
    if (!confirmed) {
      return;
    }
    const button = form.querySelector('button[type="submit"]');
    const originalText = button ? button.textContent : '';
    if (button) {
      button.disabled = true;
      button.textContent = '...';
    }
    try {
      const response = await fetch(form.action, {
        method: 'POST',
        body: new URLSearchParams(new FormData(form)),
        headers: {
          'Content-Type': 'application/x-www-form-urlencoded;charset=UTF-8'
        },
        redirect: 'follow'
      });
      if (response.url) {
        const nextUrl = new URL(response.url);
        window.history.replaceState({}, '', `${nextUrl.pathname}${nextUrl.search}`);
      } else {
        window.history.replaceState({}, '', '/messages');
      }
      lastMessagesHtml = '';
      selectedConversationKey = new URLSearchParams(window.location.search).get('phone') || '';
      await refreshMessagesPartial({ force: true, forceScroll: true, clearCompose: true });
    } catch {
      if (button) {
        button.textContent = 'Error';
      }
      return;
    } finally {
      if (button) {
        button.disabled = false;
        button.textContent = originalText || 'Eliminar';
      }
    }
  });
}

function setupNewChat() {
  document.addEventListener('click', (event) => {
    const openButton = event.target.closest('[data-open-new-chat]');
    if (openButton) {
      const form = document.querySelector('.new-chat-form');
      if (form) {
        form.hidden = false;
        const phone = form.querySelector('[name="phone"]');
        if (phone) {
          phone.focus();
        }
      }
      return;
    }
    const closeButton = event.target.closest('[data-close-new-chat]');
    if (closeButton) {
      const form = closeButton.closest('.new-chat-form');
      if (form) {
        form.reset();
        form.hidden = true;
      }
    }
  });
}

function setupConversationNavigation() {
  document.addEventListener('click', async (event) => {
    const link = event.target.closest('.conversation-item');
    if (!link || event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) {
      return;
    }
    event.preventDefault();
    const nextUrl = new URL(link.href);
    window.history.pushState({}, '', `${nextUrl.pathname}${nextUrl.search}`);
    lastMessagesHtml = '';
    selectedConversationKey = currentConversationKey();
    hasRenderedMessagesOnce = false;
    await refreshMessagesPartial({ force: true, forceScroll: true, clearCompose: true });
  });

  window.addEventListener('popstate', () => {
    lastMessagesHtml = '';
    selectedConversationKey = currentConversationKey();
    hasRenderedMessagesOnce = false;
    refreshMessagesPartial({ force: true, forceScroll: true, clearCompose: true });
  });
}

function setAttachmentFile(form, file) {
  const input = form.querySelector('input[type="file"][name="attachment"]');
  if (!input || !window.DataTransfer) {
    return false;
  }
  const transfer = new DataTransfer();
  transfer.items.add(file);
  input.files = transfer.files;
  updateAttachmentLabel(form);
  renderAttachmentPreview(form);
  return true;
}

function formatRecordingTime(ms) {
  const totalSeconds = Math.max(0, Math.floor(ms / 1000));
  const minutes = String(Math.floor(totalSeconds / 60)).padStart(2, '0');
  const seconds = String(totalSeconds % 60).padStart(2, '0');
  return `${minutes}:${seconds}`;
}

function ensureVoiceRecordingStatus(form) {
  let status = form.querySelector('[data-voice-recording-status]');
  if (status) {
    return status;
  }
  status = document.createElement('div');
  status.className = 'voice-recording-status';
  status.dataset.voiceRecordingStatus = '';
  status.hidden = true;
  const preview = form.querySelector('[data-attachment-preview]');
  if (preview) {
    preview.insertAdjacentElement('afterend', status);
  } else {
    form.insertAdjacentElement('afterbegin', status);
  }
  return status;
}

function updateVoiceRecordingStatus(form, text) {
  const status = ensureVoiceRecordingStatus(form);
  status.textContent = text;
  status.hidden = false;
}

function startVoiceRecordingUi(form, button) {
  voiceRecordingStartedAt = Date.now();
  voiceRecordingForm = form;
  voiceRecordingButton = button;
  form.classList.add('is-recording');
  button.classList.add('recording');
  button.disabled = true;
  button.setAttribute('aria-label', 'Grabando audio');
  const tick = () => {
    updateVoiceRecordingStatus(form, `Grabando audio ${formatRecordingTime(Date.now() - voiceRecordingStartedAt)} - Enviar para mandar`);
  };
  tick();
  window.clearInterval(voiceRecordingTimer);
  voiceRecordingTimer = window.setInterval(tick, 500);
}

function stopVoiceRecordingUi(form, button) {
  window.clearInterval(voiceRecordingTimer);
  voiceRecordingTimer = null;
  form.classList.remove('is-recording');
  button.classList.remove('recording');
  button.disabled = false;
  button.setAttribute('aria-label', 'Grabar audio');
  voiceRecordingForm = null;
  voiceRecordingButton = null;
  const status = form.querySelector('[data-voice-recording-status]');
  if (status) {
    status.hidden = true;
    status.textContent = '';
  }
}

function stopActiveVoiceRecording() {
  if (!voiceRecorder || voiceRecorder.state !== 'recording') {
    return Promise.resolve(true);
  }
  const form = voiceRecordingForm || document.querySelector('.chat-compose');
  if (form) {
    updateVoiceRecordingStatus(form, 'Preparando audio...');
  }
  const pending = voiceRecordingStopPromise || Promise.resolve(false);
  voiceRecorder.stop();
  return pending;
}

function setupVoiceRecording() {
  document.addEventListener('click', async (event) => {
    const button = event.target.closest('[data-voice-record]');
    if (!button) {
      return;
    }
    const form = button.closest('.chat-compose');
    if (!form) {
      return;
    }
    if (isVoiceRecording()) {
      return;
    }
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || !window.MediaRecorder) {
      window.alert('Este navegador no permite grabar audio aqui. Puedes usar Adjuntar y elegir un audio.');
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      voiceChunks = [];
      const preferred = [
        'audio/ogg;codecs=opus',
        'audio/webm;codecs=opus',
        'audio/webm'
      ].find((type) => MediaRecorder.isTypeSupported(type)) || '';
      voiceRecorder = preferred
        ? new MediaRecorder(stream, { mimeType: preferred })
        : new MediaRecorder(stream);
      voiceRecordingStopPromise = new Promise((resolve) => {
        voiceRecordingStopResolve = resolve;
      });
      voiceRecorder.addEventListener('dataavailable', (recordEvent) => {
        if (recordEvent.data && recordEvent.data.size) {
          voiceChunks.push(recordEvent.data);
        }
      });
      voiceRecorder.addEventListener('stop', () => {
        stream.getTracks().forEach((track) => track.stop());
        const type = preferred || 'audio/webm';
        const extension = type.includes('ogg') ? 'ogg' : 'webm';
        const blob = new Blob(voiceChunks, { type });
        const file = new File([blob], `nota-voz-${Date.now()}.${extension}`, { type });
        const attached = setAttachmentFile(form, file);
        stopVoiceRecordingUi(form, button);
        voiceRecorder = null;
        voiceRecordingStopPromise = null;
        if (voiceRecordingStopResolve) {
          voiceRecordingStopResolve(attached);
          voiceRecordingStopResolve = null;
        }
        if (!attached) {
          window.alert('No se pudo adjuntar la nota de voz. Usa Audio desde el boton +.');
        }
      });
      voiceRecorder.start();
      startVoiceRecordingUi(form, button);
    } catch {
      window.alert('No se pudo acceder al microfono. Revisa permisos del navegador.');
      stopVoiceRecordingUi(form, button);
    }
  });
}

function setupAttachTrigger() {
  document.addEventListener('click', (event) => {
    const menuToggle = event.target.closest('[data-toggle-attach-menu]');
    if (menuToggle) {
      event.preventDefault();
      event.stopPropagation();
      const form = menuToggle.closest('.chat-compose');
      const menu = form ? form.querySelector('[data-attach-menu]') : null;
      if (menu) {
        menu.hidden = !menu.hidden;
      }
      return;
    }

    const kindButton = event.target.closest('[data-attach-kind]');
    if (kindButton) {
      event.preventDefault();
      event.stopPropagation();
      const form = kindButton.closest('.chat-compose');
      const input = form ? form.querySelector('input[type="file"][name="attachment"]') : null;
      const menu = form ? form.querySelector('[data-attach-menu]') : null;
      if (input) {
        const acceptByKind = {
          media: 'image/*,video/*,.heic,.heif',
          document: '.pdf,.doc,.docx,.xls,.xlsx,.ppt,.pptx,.txt,.csv,.zip,.rar,.7z,application/*,text/*'
        };
        input.value = '';
        input.setAttribute('accept', acceptByKind[kindButton.dataset.attachKind] || '');
        if (menu) {
          menu.hidden = true;
        }
        input.click();
      }
      return;
    }

    document.querySelectorAll('[data-attach-menu]').forEach((menu) => {
      if (!menu.contains(event.target)) {
        menu.hidden = true;
      }
    });

    const button = event.target.closest('[data-open-attachment]');
    if (!button) {
      return;
    }
    const form = button.closest('.chat-compose');
    const input = form ? form.querySelector('input[type="file"][name="attachment"]') : null;
    if (input) {
      input.click();
    }
  });
}

function ensureEmojiPanel(form) {
  let panel = form.querySelector('[data-emoji-panel]');
  if (panel) {
    return panel;
  }
  panel = document.createElement('div');
  panel.className = 'emoji-panel';
  panel.dataset.emojiPanel = '';
  panel.hidden = true;
  panel.innerHTML = CHAT_EMOJIS.map((emoji) => (
    `<button type="button" class="emoji-option" data-emoji="${emoji}" title="${emoji}">${emoji}</button>`
  )).join('');
  form.appendChild(panel);
  return panel;
}

function insertEmoji(textarea, emoji) {
  if (!textarea) {
    return;
  }
  textarea.focus();
  const start = textarea.selectionStart || 0;
  const end = textarea.selectionEnd || 0;
  if (typeof textarea.setRangeText === 'function') {
    textarea.setRangeText(emoji, start, end, 'end');
  } else {
    textarea.value = `${textarea.value.slice(0, start)}${emoji}${textarea.value.slice(end)}`;
    textarea.selectionStart = start + emoji.length;
    textarea.selectionEnd = start + emoji.length;
  }
  textarea.dispatchEvent(new Event('input', { bubbles: true }));
}

function setupEmojiPicker() {
  document.addEventListener('click', (event) => {
    const emojiButton = event.target.closest('.emoji-button');
    if (emojiButton) {
      event.preventDefault();
      event.stopPropagation();
      const form = emojiButton.closest('.chat-compose');
      const panel = form ? ensureEmojiPanel(form) : null;
      const attachMenu = form ? form.querySelector('[data-attach-menu]') : null;
      if (attachMenu) {
        attachMenu.hidden = true;
      }
      if (panel) {
        panel.hidden = !panel.hidden;
      }
      return;
    }

    const emojiOption = event.target.closest('[data-emoji]');
    if (emojiOption) {
      event.preventDefault();
      event.stopPropagation();
      const form = emojiOption.closest('.chat-compose');
      const textarea = form ? form.querySelector('textarea[name="text"]') : null;
      insertEmoji(textarea, emojiOption.dataset.emoji || emojiOption.textContent || '');
      const panel = form ? form.querySelector('[data-emoji-panel]') : null;
      if (panel) {
        panel.hidden = true;
      }
      return;
    }

    document.querySelectorAll('[data-emoji-panel]').forEach((panel) => {
      if (!panel.contains(event.target)) {
        panel.hidden = true;
      }
    });
  });
}

function setupChatSearch() {
  document.addEventListener('input', (event) => {
    const input = event.target.closest('[data-chat-search]');
    if (!input) {
      return;
    }
    const needle = input.value.trim().toLowerCase();
    document.querySelectorAll('.conversation-item-wrap').forEach((item) => {
      item.hidden = needle && !item.textContent.toLowerCase().includes(needle);
    });
  });
}
