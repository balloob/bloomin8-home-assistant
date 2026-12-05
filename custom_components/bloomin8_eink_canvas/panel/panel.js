import { LitElement, html, nothing } from "https://cdn.jsdelivr.net/npm/lit@3.3.1/+esm";
import { repeat } from "https://cdn.jsdelivr.net/npm/lit@3.3.1/directives/repeat.js/+esm";
import Sortable from "https://cdn.jsdelivr.net/npm/sortablejs@1.15.7/modular/sortable.esm.js";

const DOMAIN = "bloomin8_eink_canvas";
const DIALOG_HISTORY_KEY = "bloomin8Dialog";
const NEXT_TRACK = 32;
const SECONDS_PER_HOUR = 60 * 60;
const DEFAULT_DURATION = 3 * SECONDS_PER_HOUR;
const MAX_CROP_ZOOM = 4;
const MANAGE_GALLERIES = "/manage";
const stylesheet = new URL("./panel.css", import.meta.url);
stylesheet.search = new URL(import.meta.url).search;
document.fonts.add(new FontFace(
  "BLOOMIN8 Geist",
  'url("https://cdn.jsdelivr.net/npm/geist@1.9.2/dist/fonts/geist-sans/Geist-Variable.woff2")',
  { weight: "100 900", display: "swap" },
));

function scheduleFromDurations(items, hours) {
  const firstStart = 6 * SECONDS_PER_HOUR;
  const midnight = 24 * SECONDS_PER_HOUR;
  const durations = items.map(item => {
    const seconds = Math.round(hours === "" ? item.duration : Number(hours) * SECONDS_PER_HOUR);
    return Number.isFinite(seconds) && seconds > 0 ? seconds : DEFAULT_DURATION;
  });
  const total = durations.reduce((sum, seconds) => sum + seconds, 0);
  const scale = Math.min(1, (midnight - firstStart) / total);
  let elapsed = 0;
  let previous = firstStart - 1;
  return items.map((item, index) => {
    // Leave one second for each remaining start when unequal durations need to fit in a day.
    const earliest = Math.min(previous + 1, midnight - 1);
    const latest = midnight - (items.length - index);
    const start = Math.max(earliest, Math.min(firstStart + Math.round(elapsed * scale), latest));
    elapsed += durations[index];
    previous = start;
    return { ...item, time: new Date(start * 1000).toISOString().slice(11, 19) };
  });
}

function scheduleOrder(items) {
  const slot = (item) => {
    const [hour, minute, second = "0"] = (item.time || "00:00:00").split(":");
    return Number(hour) * 3600 + Number(minute) * 60 + Number(second);
  };
  return [...items].sort((a, b) => slot(a) - slot(b));
}

function heicStill(bytes) {
  const view = new DataView(bytes);
  const tag = (offset) => String.fromCharCode(...new Uint8Array(bytes, offset, 4));
  if (bytes.byteLength < 16 || tag(4) !== "ftyp") return;

  // A Live Photo export can join two complete files. Walk their top-level boxes
  // so a matching byte sequence inside a video frame cannot select the still.
  let start;
  for (let offset = 0; offset + 8 <= bytes.byteLength;) {
    let size = view.getUint32(offset);
    let header = 8;
    if (size === 1) {
      if (offset + 16 > bytes.byteLength) return;
      size = Number(view.getBigUint64(offset + 8));
      header = 16;
    } else if (!size) {
      size = bytes.byteLength - offset;
    }
    if (size < header || size > bytes.byteLength - offset) return;
    if (tag(offset + 4) === "ftyp") {
      if (start !== undefined) return new Blob([new Uint8Array(bytes, start, offset - start)], { type: "image/heic" });
      for (let brand = offset + header; brand + 4 <= offset + size; brand += 4) {
        if (brand !== offset + header + 4 && ["heic", "heix", "hevc", "hevx"].includes(tag(brand))) {
          start = offset;
          break;
        }
      }
    }
    offset += size;
  }
  if (start !== undefined) return new Blob([new Uint8Array(bytes, start)], { type: "image/heic" });
}

class Bloomin8LibraryPanel extends LitElement {
  static properties = {
    narrow: { type: Boolean },
    _frames: { state: true },
    _frameId: { state: true },
    _busy: { state: true },
    _error: { state: true },
    _notice: { state: true },
    _section: { state: true },
    _galleries: { state: true },
    _gallery: { state: true },
    _ripples: { state: true },
    _ripplePreview: { state: true },
    _rippleChoice: { state: true },
    _managedGallery: { state: true },
    _libraryImages: { state: true },
    _previewImage: { state: true },
    _playlistChoices: { state: true },
    _playlistTarget: { state: true },
    _sendingPhoto: { state: true },
    _deletingPreview: { state: true },
    _uploadDraft: { state: true },
    _playlist: { state: true },
    _playlists: { state: true },
    _draft: { state: true },
    _dirty: { state: true },
    _adding: { state: true },
    _pickerFilter: { state: true },
    _pickerChanges: { state: true },
    _playlistSettings: { state: true },
    _playlistNameConflict: { state: true },
    _playlistRemoval: { state: true },
    _canAdvance: { state: true },
    _advancingFrames: { state: true },
    _currentPhoto: { state: true },
    _estimatedPhoto: { state: true },
    _activePlaylist: { state: true },
    _singlePhoto: { state: true },
    _lastFrame: { state: true },
    _deleting: { state: true },
    _selectedImages: { state: true },
    _syncing: { state: true },
  };

  constructor() {
    super();
    this._frames = [];
    this._advancingFrames = [];
    this._galleries = [];
    this._libraryImages = [];
    this._playlists = [];
    this._selectedImages = new Set();
    this._pickerChanges = new Map();
    this._cropPointers = new Map();
  }

  set hass(hass) {
    const frame = this._frames.find(({ id }) => id === this._frameId);
    if ([frame?.battery_entity_id, frame?.idle_entity_id].some(
      (id) => id && this._hass?.states?.[id] !== hass.states?.[id]
    )) {
      this.requestUpdate();
    }
    this._hass = hass;
    const dark = Boolean(hass.themes?.darkMode);
    this.toggleAttribute("dark", dark);
    this._updatePlayback();
    this._initialize();
  }

  connectedCallback() {
    super.connectedCallback();
    this._navigationWindow = window;
    try {
      // Home Assistant handles browser navigation in the window that hosts the panel.
      if (window.parent.history) this._navigationWindow = window.parent;
    } catch {}
    this._navigationPath = this._navigationWindow.location.pathname;
    this._navigationWindow.addEventListener("popstate", this._onPopState);
    this._initialize();
  }

  disconnectedCallback() {
    this._closeRipplePreview();
    this._navigationWindow.removeEventListener("popstate", this._onPopState);
    clearTimeout(this._noticeTimeout);
    this._notice = "";
    this._sortable?.destroy();
    this._sortable = undefined;
    super.disconnectedCallback();
  }

  _initialize() {
    if (!this._hass || !this.isConnected || this._initialized) return;
    this._initialized = true;
    this._run(async () => {
      this._frames = await this._hass.callWS({ type: `${DOMAIN}/frames` });
      try {
        this._lastFrame = localStorage.getItem(this._storageKey);
      } catch {}
      if (this._frames.length === 1) await this._selectFrame(this._frames[0].id);
    });
  }

  get _storageKey() {
    return `${DOMAIN}.lastFrame.${this._hass.user?.id ?? "default"}`;
  }

  _call(command, fields = {}) {
    return this._hass.callWS({
      type: `${DOMAIN}/${command}`,
      entry_id: this._frameId,
      ...fields,
    });
  }

  _update(operation, fields = {}) {
    return this._call("library/update", { update: { operation, ...fields } });
  }

  async _run(action, button) {
    if (this._busy) return;
    this._error = "";
    this._notice = "";
    this._busy = true;
    const menu = button?.closest(".photo-menu");
    if (menu) {
      button = menu.querySelector("summary");
      menu.open = false;
      button.focus();
    }
    this._busyButton = button;
    button?.setAttribute("aria-busy", "true");
    try {
      await action();
    } catch (error) {
      this._error = error?.message || String(error);
    } finally {
      button?.removeAttribute("aria-busy");
      this._busyButton = undefined;
      this._busy = false;
    }
  }

  async _selectFrame(id) {
    this._frameId = id;
    this._lastFrame = id;
    try {
      localStorage.setItem(this._storageKey, id);
    } catch {}
    this._section = undefined;
    this._updatePlayback();
    this._galleries = [];
    this._playlists = [];
    this._libraryImages = [];
    this._playlist = undefined;
    this._gallery = undefined;
    this._managedGallery = undefined;
    this._previewImage = undefined;
    this._closeUpload();
    this._cancelDeleteImages();
    this._closeDraft();
    if (this._frames.find((frame) => frame.id === id)?.library_synced === false) {
      await this._syncLibrary(true);
    } else {
      await Promise.all([this._loadGalleries(), this._loadPlaylists(), this._loadAllPhotos()]);
    }
  }

  _updatePlayback() {
    const entityId = this._frames.find((frame) => frame.id === this._frameId)?.entity_id;
    const player = this._hass.states?.[entityId];
    this._canAdvance = Boolean(player?.attributes.supported_features & NEXT_TRACK);
    // The library copy of the photo on screen, which can have another name than the one the frame reports.
    this._currentPhoto = player?.attributes.library_photo ?? player?.attributes.media_content_id;
    this._estimatedPhoto = player?.attributes.playback_estimated;
    this._activePlaylist = player?.attributes.media_playlist;
    this._singlePhoto = Boolean(this._currentPhoto && player?.attributes.play_type === 0);
  }

  _openSection(section) {
    this._section = section;
  }

  _backFromSection() {
    if (this._busy) return;
    if (this._section === "ripples") {
      this._closeRipplePreview();
      this._section = undefined;
      this._error = "";
      this.updateComplete.then(() => this.renderRoot.querySelector(".library-actions summary")?.focus());
      return;
    }
    if (this._adding) {
      if (!this._pickerChanges.size || window.confirm("Discard photo selection?")) this._closePicker();
    } else if (this._playlistRemoval) {
      this._playlistRemoval = undefined;
    } else if (this._draft) {
      if (this._dirty && !window.confirm("Discard unsaved playlist changes?")) return;
      this._closeDraft();
      if (this._playlist || this._section !== "playlist") return;
      this._backFromSection();
    } else if (this._playlist && this._section === "playlists") {
      this._playlist = undefined;
    } else {
      this.renderRoot.querySelector(".library-dialog").close();
      const managingGalleries = this._section === "manage-galleries";
      this._section = undefined;
      this._playlist = undefined;
      if (managingGalleries) return;
      this._run(() => Promise.all([this._loadPlaylists(), this._loadAllPhotos()]));
    }
  }

  _cancelDeleteImages() {
    this._deleting = false;
    this._selectedImages = new Set();
  }

  async _loadGalleries() {
    this._galleries = await this._call("galleries");
    if (!this._galleries.some(({ name }) => name === this._gallery)) {
      this._gallery = undefined;
      this._cancelDeleteImages();
    }
  }

  _setGalleryFilter(event) {
    const name = event.currentTarget.value;
    if (name === MANAGE_GALLERIES) {
      event.currentTarget.value = this._gallery ?? "";
      this._managedGallery = this._gallery ?? this._galleries[0]?.name;
      this._section = "manage-galleries";
      return;
    }
    this._gallery = name || undefined;
    this._cancelDeleteImages();
  }

  _renameGallery(event) {
    event.preventDefault();
    const label = new FormData(event.currentTarget).get("label").trim();
    if (!label) return;
    this._run(async () => {
      await this._update("rename_gallery", { name: this._managedGallery, label });
      await this._loadGalleries();
      this._notice = "Gallery renamed.";
    }, event.submitter);
  }

  _deleteGallery(event) {
    const { name, label = name } = this._galleries.find(({ name }) => name === this._managedGallery);
    if (!window.confirm(`Delete “${label}” and all its image files?`)) return;
    this._run(async () => {
      await this._update("delete_gallery", { name });
      await this._loadGalleries();
      this._managedGallery = this._galleries[0]?.name;
      await Promise.all([this._loadAllPhotos(), this._loadPlaylists()]);
      this._notice = "Gallery deleted.";
    }, event.currentTarget);
  }

  async _chooseUpload(event) {
    const input = event.currentTarget;
    const file = input.files[0];
    if (!file) return;
    this._error = "";
    const dithered = input.id === "dithered-file";
    const gallery = this._gallery ?? (this._galleries.find(({ name }) => name === "default") ?? this._galleries[0])?.name ?? "default";
    this._uploadDraft = {
      file, gallery, reading: true, framing: dithered ? "dithered" : "cover",
      crop: { x: 0.5, y: 0.5, zoom: 1 },
    };
    await this.updateComplete;
    this.renderRoot.querySelector(".upload-preview")?.showModal();
    this._syncDialogHistory();
    let errorMessage = "Could not read the selected file. Save a copy to your device and select it again.";
    try {
      // A mobile file picker can grant temporary access to a cloud photo.
      const bytes = await file.arrayBuffer();
      if (this._uploadDraft?.file !== file) return;
      if (!bytes.byteLength || bytes.byteLength !== file.size) throw new Error();
      const still = !dithered && heicStill(bytes);
      let copy;
      if (still) {
        errorMessage = "Could not convert the HEIC photo. Try a JPEG copy.";
        const { heicTo } = await import("https://cdn.jsdelivr.net/npm/heic-to@1.6.7/dist/csp/heic-to.js");
        const jpeg = await heicTo({ blob: still, type: "image/jpeg", quality: 0.95 });
        if (this._uploadDraft?.file !== file) return;
        copy = new File([jpeg], file.name.replace(/\.[^.]+$/, "") + ".jpg", { type: "image/jpeg" });
      } else {
        copy = new File([bytes], file.name, { type: file.type });
      }
      this._uploadDraft = { ...this._uploadDraft, reading: false, ready: true, file: copy, url: dithered ? undefined : URL.createObjectURL(copy) };
    } catch {
      if (this._uploadDraft?.file !== file) return;
      this._uploadDraft = { ...this._uploadDraft, reading: false };
      this._error = errorMessage;
    }
  }

  _retryUploadPreview({ file, url }) {
    if (this._uploadDraft?.url !== url) return;
    if (!url.startsWith("blob:")) {
      this._uploadDraft = { ...this._uploadDraft, previewFailed: true };
      return;
    }
    const reader = new FileReader();
    reader.onloadend = () => {
      if (this._uploadDraft?.url !== url) return;
      URL.revokeObjectURL(url);
      this._uploadDraft = reader.result
        ? { ...this._uploadDraft, url: reader.result }
        : { ...this._uploadDraft, previewFailed: true };
    };
    reader.readAsDataURL(file);
  }

  _closeUpload() {
    if (this._uploadDraft) this._error = "";
    if (this._uploadDraft?.url?.startsWith("blob:")) URL.revokeObjectURL(this._uploadDraft.url);
    this._uploadDraft = undefined;
    this._cropPointers.clear();
  }

  _startCrop(event) {
    if (this._busy || event.button !== 0 || this._cropPointers.size >= 2) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    this._cropPointers.set(event.pointerId, event);
  }

  _dragCrop(event, ratio) {
    const previous = this._cropPointers.get(event.pointerId);
    if (!previous || this._busy) return;
    const other = [...this._cropPointers.values()].find((pointer) => pointer !== previous);
    this._cropPointers.set(event.pointerId, event);

    const { left, top, width, height } = event.currentTarget.getBoundingClientRect();
    const beforeX = ((previous.clientX + (other ?? previous).clientX) / 2 - left) / width - 0.5;
    const beforeY = ((previous.clientY + (other ?? previous).clientY) / 2 - top) / height - 0.5;
    const afterX = ((event.clientX + (other ?? event).clientX) / 2 - left) / width - 0.5;
    const afterY = ((event.clientY + (other ?? event).clientY) / 2 - top) / height - 0.5;
    let zoom = this._uploadDraft.crop.zoom;
    if (other) {
      const before = Math.hypot(previous.clientX - other.clientX, previous.clientY - other.clientY);
      const after = Math.hypot(event.clientX - other.clientX, event.clientY - other.clientY);
      if (before > 0) zoom *= after / before;
    }
    this._adjustCrop(ratio, zoom, beforeX, beforeY, afterX, afterY);
  }

  _adjustCrop(ratio, zoom, beforeX = 0, beforeY = 0, afterX = 0, afterY = 0) {
    const draft = this._uploadDraft;
    const old = draft.crop;
    const relativeAspect = draft.aspect / ratio;
    const width = Math.max(1, relativeAspect);
    const height = Math.max(1, 1 / relativeAspect);
    zoom = Math.max(1, Math.min(MAX_CROP_ZOOM, zoom));
    // Keep the same point in the photo under the midpoint of the gesture.
    const x = old.x + beforeX / (width * old.zoom) - afterX / (width * zoom);
    const y = old.y + beforeY / (height * old.zoom) - afterY / (height * zoom);
    const minX = 0.5 / (width * zoom);
    const minY = 0.5 / (height * zoom);
    this._uploadDraft = { ...draft, crop: {
      x: Math.max(minX, Math.min(1 - minX, x)),
      y: Math.max(minY, Math.min(1 - minY, y)),
      zoom,
    } };
  }

  _upload(event) {
    const dialog = event.currentTarget.closest("dialog");
    const { file, framing, gallery, crop } = this._uploadDraft;
    const data = new FormData();
    data.set("image", file);
    if (framing !== "dithered") data.set("gallery", gallery);
    data.set("framing", framing);
    if (framing === "cover") data.set("crop", JSON.stringify([crop.x, crop.y, crop.zoom]));
    this._run(async () => {
      const response = await this._hass.fetchWithAuth(
        `/api/${DOMAIN}/${encodeURIComponent(this._frameId)}/image`,
        { method: "POST", body: data }
      );
      if (!response.ok) throw new Error(await response.text() || "The upload failed.");
      if (framing === "dithered") {
        this._notice = "Pre-dithered file sent to the canvas.";
        dialog.close();
        return;
      }
      const image = await response.json();
      this._libraryImages = [...this._libraryImages.filter(({ path }) => path !== image.path), image];
      this._notice = "Image uploaded.";
      await this._previewPhoto(image, this._filteredPhotos());
      dialog.close();
    }, event.currentTarget);
  }

  _selectImage(path, selected) {
    const paths = new Set(this._selectedImages);
    if (selected) paths.add(path);
    else paths.delete(path);
    this._selectedImages = paths;
  }

  _deleteImages(event) {
    const paths = [...this._selectedImages];
    const label = paths.length === 1 ? "this image file" : `${paths.length} image files`;
    if (!paths.length || !window.confirm(`Delete ${label} from the frame? This also affects playlists that use the images.`)) return;
    this._run(async () => {
      const { deleted, failed } = await this._update("delete_images", { paths });
      const removed = new Set(deleted);
      this._libraryImages = this._libraryImages.filter(({ path }) => !removed.has(path));
      this._selectedImages = new Set(failed);
      this._deleting = Boolean(failed.length);
      if (deleted.length) this._notice = deleted.length === 1 ? "Image deleted." : `${deleted.length} images deleted.`;
      if (failed.length) this._error = `The frame could not delete ${failed.length} selected files.`;
    }, event.currentTarget);
  }

  async _loadPlaylists() {
    this._playlists = await this._call("playlists");
  }

  _openPlaylist(name, button) {
    this._run(async () => {
      this._playlist = await this._call("playlists", { name });
      this._section ??= "playlist";
    }, button);
  }

  _editPlaylist(playlist = {}, originalName = "") {
    this._playlistSettings = !originalName;
    this._playlistNameConflict = false;
    const items = (playlist.list ?? []).map(item => ({ ...item }));
    const duration = items[0]?.duration ?? DEFAULT_DURATION;
    this._draft = {
      originalName,
      name: playlist.name ?? originalName,
      type: playlist.type ?? "duration",
      time_offset: playlist.time_offset ?? "",
      hours: items.every(item => (item.duration ?? DEFAULT_DURATION) === duration)
        ? String(duration / SECONDS_PER_HOUR) : "",
      items: playlist.type === "time" ? scheduleOrder(items) : items,
    };
    this._dirty = false;
    this._closePicker();
  }

  _closeDraft() {
    this._draft = undefined;
    this._playlistRemoval = undefined;
    this._dirty = false;
    this._closePicker();
  }

  _changeDraft(changes) {
    const draft = { ...this._draft, ...changes };
    if (draft.type === "time" && (changes.items || changes.type)) {
      if (this._draft.type !== "time" || !this._draft.items.length) {
        draft.items = scheduleFromDurations(draft.items, draft.hours);
      } else {
        draft.items = scheduleOrder(draft.items);
      }
    }
    this._draft = draft;
    this._dirty = true;
  }

  _addImages(event) {
    this._run(async () => {
      await this._loadAllPhotos();
      this._pickerFilter = "";
      this._adding = true;
    }, event.currentTarget);
  }

  _closePicker() {
    this._adding = false;
    this._pickerChanges = new Map();
  }

  async _loadAllPhotos() {
    const { images } = await this._call("galleries", { all_images: true });
    this._libraryImages = images;
    if (!this._galleries.some(({ name }) => name === this._pickerFilter)) this._pickerFilter = "";
  }

  _pickPhoto(image, checked) {
    const changes = new Map(this._pickerChanges);
    if (checked) changes.set(image.path, { ...image, name: image.path });
    else changes.delete(image.path);
    this._pickerChanges = changes;
  }

  _applyPicker() {
    this._changeDraft({
      items: [...this._draft.items, ...this._pickerChanges.values()],
    });
    this._closePicker();
  }

  _moveItem(from, to) {
    if (this._busy || !Number.isInteger(from) || !Number.isInteger(to)
        || from === to || to < 0 || to >= this._draft.items.length) return;
    const items = [...this._draft.items];
    const [item] = items.splice(from, 1);
    items.splice(to, 0, item);
    this._changeDraft({ items });
  }

  _updatePlaylistSort() {
    const grid = this.renderRoot.querySelector(".playlist-sortable");
    if (grid === this._sortable?.el) {
      this._sortable?.option("disabled", this._busy);
      return;
    }
    this._sortable?.destroy();
    this._sortable = undefined;
    if (!grid) return;
    let anchor;
    this._sortable = Sortable.create(grid, {
      handle: ".playlist-tile",
      animation: matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : 140,
      delay: 220,
      delayOnTouchOnly: true,
      touchStartThreshold: 5,
      forceFallback: true,
      fallbackTolerance: 4,
      fallbackClass: "playlist-drag-image",
      ghostClass: "playlist-drop-slot",
      scroll: grid.closest("dialog"),
      scrollSensitivity: 56,
      scrollSpeed: 14,
      bubbleScroll: false,
      disabled: this._busy,
      onChoose: ({ item }) => { anchor = item.nextSibling; },
      onEnd: ({ item, oldDraggableIndex, newDraggableIndex, originalEvent }) => {
        // Lit keeps its list markers in place while Sortable moves the tile.
        grid.insertBefore(item, anchor ?? null);
        if (this.isConnected && this._draft && !originalEvent?.type.endsWith("cancel")) {
          this._moveItem(oldDraggableIndex, newDraggableIndex);
        }
      },
    });
  }

  async _reorderFromKeyboard(event, index) {
    if (!event.altKey || !event.key.startsWith("Arrow")) return;
    const grid = event.currentTarget.closest("ol");
    const columns = getComputedStyle(grid).gridTemplateColumns.split(" ").length;
    const offset = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -columns, ArrowDown: columns }[event.key];
    if (!offset) return;
    event.preventDefault();
    const target = index + offset;
    this._moveItem(index, target);
    await this.updateComplete;
    grid.children[target]?.querySelector("button")?.focus();
  }

  _removePlaylistPhotos() {
    if (!this._playlistRemoval?.size || !window.confirm("Remove the selected photos from this playlist?")) return;
    this._changeDraft({ items: this._draft.items.filter((_, i) => !this._playlistRemoval.has(i)) });
    this._playlistRemoval = undefined;
  }

  get _playlistNameHasSpaces() {
    return this._draft && this._draft.name !== this._draft.originalName && /\s/u.test(this._draft.name);
  }

  _savePlaylist(event) {
    event.preventDefault();
    const draft = this._draft;
    const name = draft.name;
    if (!name.trim() || this._playlistNameHasSpaces || this._playlistRemoval) return;
    if (name !== draft.originalName && this._playlists.some(playlist =>
      playlist.name !== draft.originalName && playlist.name.toLowerCase() === name.toLowerCase())) {
      this._playlistNameConflict = true;
      this.renderRoot.querySelector(".playlist-name").focus();
      return;
    }
    const duration = draft.hours === "" ? undefined : Math.round(Number(draft.hours) * SECONDS_PER_HOUR);
    const items = draft.type === "time" ? scheduleOrder(draft.items) : draft.items;
    const playlist = {
      name,
      type: draft.type,
      list: items.map((item) => draft.type === "time"
        ? { name: item.name, time: item.time || "00:00:00" }
        : { name: item.name, duration: duration ?? item.duration ?? DEFAULT_DURATION }),
    };
    if (draft.type === "time" && draft.time_offset !== "") {
      playlist.time_offset = Number(draft.time_offset);
    }
    this._run(async () => {
      await this._update("save_playlist", { playlist, original_name: draft.originalName || null });
      this._playlist = { ...playlist, list: playlist.list.map((item, index) => ({ ...items[index], ...item })) };
      this._closeDraft();
      await this._loadPlaylists();
      this._notice = "Playlist saved.";
    }, event.submitter);
  }

  _duplicatePlaylist() {
    const base = `${this._playlist.name.replaceAll(" ", "_")}-copy`;
    const names = new Set(this._playlists.map(({ name }) => name.toLowerCase()));
    let name = base;
    for (let i = 2; names.has(name.toLowerCase()); i++) name = `${base}-${i}`;
    this._editPlaylist({ ...this._playlist, name });
    this._playlistSettings = false;
    this._dirty = true;
  }

  _deletePlaylist(event) {
    const name = this._playlist.name;
    if (!window.confirm(`Delete playlist “${name}”?`)) return;
    this._run(async () => {
      await this._update("delete_playlist", { name });
      this._playlist = undefined;
      this._playlists = this._playlists.filter((playlist) => playlist.name !== name);
      this._notice = "Playlist deleted.";
    }, event.currentTarget);
  }

  async _previewPhoto(image, photos, playlist) {
    this._previewPlaylist = playlist;
    this._previewPhotos = photos.filter((photo) => photo.path);
    await this._showPreviewAt(this._previewPhotos.indexOf(image));
  }

  async _showPreviewAt(index) {
    const image = this._previewPhotos?.[index];
    if (!image) return;
    this._playlistChoices = undefined;
    this._previewIndex = index;
    this._error = "";
    this._previewImage = image;
    await this.updateComplete;
    this.renderRoot.querySelector(".photo-preview")?.showModal();
    this._syncDialogHistory();
    if (!image.thumbnail && this._previewImage === image) this._retryPreview(false);
  }

  _startPreviewSwipe(event) {
    this._previewTouch = !this._photoBusy && !this._playlistChoices && event.touches.length === 1 && !event.target.closest("button")
      ? event.touches[0] : undefined;
  }

  _endPreviewSwipe(event) {
    const start = this._previewTouch;
    this._previewTouch = undefined;
    const end = event.changedTouches[0];
    if (!start || this._photoBusy || end.identifier !== start.identifier) return;
    const dx = end.clientX - start.clientX;
    const dy = end.clientY - start.clientY;
    if (Math.abs(dx) < 48 || Math.abs(dx) < Math.abs(dy) * 1.5) return;
    this._photoBackdropStart = false;
    this._showPreviewAt(this._previewIndex + Math.sign(dx));
  }

  async _choosePhotoPlaylist(event) {
    await this._run(async () => {
      const choices = await this._call("playlists", { photo: this._previewImage.path });
      this._playlistTarget = choices.find(({ included }) => !included)?.name ?? "";
      this._playlistChoices = choices;
    }, event.currentTarget);
    await this.updateComplete;
    const form = this.renderRoot.querySelector(".photo-playlist-picker");
    (form?.querySelector("select:not(:disabled)") ?? form?.querySelector("button"))?.focus();
  }

  _addPreviewToPlaylist(event) {
    event.preventDefault();
    const name = this._playlistTarget;
    const time = event.currentTarget.elements.time?.value;
    this._run(async () => {
      const result = await this._update("add_photo_to_playlist", {
        name, path: this._previewImage.path, ...(time ? { time: time.length === 5 ? time + ":00" : time } : {}),
      });
      this._playlistChoices = undefined;
      this._notice = result.added ? `Photo added to ${name}.` : `Photo is already in ${name}.`;
      await this._loadPlaylists();
    }, event.submitter);
  }

  async _sendPhoto(event, playlist) {
    if (this._playbackBusy) return;
    const dialog = event.currentTarget.closest("dialog");
    const { path } = this._previewImage;
    this._sendingPhoto = true;
    try {
      if (playlist) {
        const index = playlist.list.indexOf(this._previewPhotos[this._previewIndex]);
        await this._play(event.currentTarget, "play_from_photo", { name: playlist.name, index, path },
          "Playlist started from this photo.", () => dialog.close());
      } else {
        await this._play(event.currentTarget, "show_image", { path }, "Image sent to the frame.", () => dialog.close());
      }
    } finally {
      this._sendingPhoto = false;
    }
  }

  _removePreviewFromPlaylist(event) {
    const { name, list } = this._previewPlaylist;
    if (!window.confirm(`Remove this photo from “${name}”? It will stay in your library.`)) return;
    const dialog = event.currentTarget.closest("dialog");
    const index = list.indexOf(this._previewPhotos[this._previewIndex]);
    this._run(async () => {
      await this._update("remove_photo_from_playlist", { name, index, path: this._previewImage.path });
      this._playlist = await this._call("playlists", { name });
      dialog.close();
      this._notice = "Photo removed from playlist.";
      await this._loadPlaylists();
    }, event.currentTarget);
  }

  _deletePreviewPhoto(event) {
    if (this._busy || !window.confirm("Delete this photo file from the canvas? This affects every playlist that uses it.")) return;
    const dialog = event.currentTarget.closest("dialog");
    const { path } = this._previewImage;
    this._run(async () => {
      this._deletingPreview = true;
      try {
        await this._update("delete_image", { path });
        this._libraryImages = this._libraryImages.filter((photo) => photo.path !== path);
        dialog.close();
      } finally {
        this._deletingPreview = false;
      }
    });
  }

  get _photoBusy() {
    return this._busy || this._sendingPhoto || this._deletingPreview;
  }

  _closePhotoFromBackdrop(event) {
    const startedOutside = this._photoBackdropStart;
    this._photoBackdropStart = false;
    if (startedOutside && event.target === event.currentTarget && !this._photoBusy) {
      event.currentTarget.close();
    }
  }

  async _retryPreview(wake) {
    const image = this._previewImage;
    if (!image || image.loading) return;
    const pending = { ...image, thumbnail: null, loading: true, manualRetry: wake };
    this._previewImage = pending;
    try {
      const refreshed = await this._call("library/preview", { path: image.path, wake });
      if (this._previewImage !== pending) return;
      if (!refreshed.thumbnail) throw new Error("Preview unavailable");
      const url = new URL(refreshed.thumbnail, document.baseURI);
      if (url.protocol === "http:" || url.protocol === "https:") {
        // The repaired preview can have the same URL as the failed request.
        url.searchParams.set("_", Date.now());
      }
      refreshed.thumbnail = url.href;
      this._previewImage = { ...refreshed, retried: true };
      this._libraryImages = this._libraryImages.map((photo) => photo.path === image.path ? refreshed : photo);
    } catch {
      if (this._previewImage === pending) this._previewImage = { ...image, thumbnail: null };
    }
  }

  get _playbackBusy() {
    return this._busy || this._advancingFrames.includes(this._frameId);
  }

  async _nextPhoto() {
    if (this._playbackBusy) return;
    const id = this._frameId;
    this._advancingFrames = [...this._advancingFrames, id];
    this._error = "";
    this._notice = "";
    try {
      await this._update("next");
      if (id === this._frameId) this._notice = "Advanced to the next image.";
    } catch (error) {
      const frame = this._frames.find(frame => frame.id === id);
      this._error = `Could not advance ${frame?.name ?? "the frame"}. ${error?.message || String(error)}`;
    } finally {
      this._advancingFrames = this._advancingFrames.filter(frameId => frameId !== id);
    }
  }

  _play(button, operation, fields, notice, onSuccess) {
    if (this._playbackBusy) return;
    return this._run(async () => {
      await this._update(operation, fields);
      this._notice = notice;
      onSuccess?.();
    }, button);
  }

  _refresh() {
    if (window.confirm("Refresh the library? This can wake the frame and use battery while it syncs photos and playlists.")) {
      this._run(() => this._syncLibrary());
    }
  }

  async _syncLibrary(initial = false) {
    this._syncing = initial ? "initial" : "refresh";
    try {
      let result;
      try {
        result = await this._call("library/refresh", { initial });
        this._frames = this._frames.map((frame) => frame.id === this._frameId
          ? { ...frame, library_synced: true }
          : frame);
      } finally {
        await Promise.all([this._loadGalleries(), this._loadPlaylists()]);
        await this._loadAllPhotos();
      }
      if (!initial) this._notice = "Library refreshed.";
      const warnings = [];
      const unreadable = this._playlists.filter(item => item.unreadable).map(item => item.name);
      if (unreadable.length) warnings.push(`Could not read these playlists: ${unreadable.join(", ")}.`);
      if (result.missing_previews) warnings.push(`Could not cache ${result.missing_previews} photo previews. Refresh to try again.`);
      this._error = warnings.join(" ");
    } finally {
      this._syncing = undefined;
    }
  }

  _renderFrameMenu() {
    const frame = this._frames.find(({ id }) => id === this._frameId);
    const state = this._hass.states?.[frame.battery_entity_id]?.state;
    const value = state != null && Number.isFinite(Number(state)) ? Number(state) : frame.battery;
    const battery = Number.isFinite(value) && value >= 0 && value <= 100 ? Math.round(value) : null;
    return html`
      <details class="overflow frame-menu" @focusout=${this._closeMenuOnBlur} @keydown=${this._closeMenuOnEscape}>
        <summary class="button frame-trigger">
          <span class="frame-name">${frame.name}</span>
          ${battery !== null ? html`<span class="frame-battery" aria-label=${`Battery ${battery}%`}>
            <span class="battery-icon" aria-hidden="true"></span>${battery}%
          </span>` : nothing}
          <span class="dropdown-chevron" aria-hidden="true"></span>
        </summary>
        <div class="overflow-items">
          ${this._frames.length === 1 ? html`<em>No other canvases</em>` : this._frames.map(({ id, name }) => html`
            <button type="button" class="button button-ghost" aria-current=${id === this._frameId ? "true" : nothing} ?disabled=${this._busy}
              @click=${(event) => {
                const menu = event.currentTarget.closest("details");
                menu.querySelector("summary").focus();
                menu.open = false;
                if (id !== this._frameId) this._run(() => this._selectFrame(id));
              }}>${name}</button>`)}
        </div>
      </details>`;
  }

  _closeMenuOnBlur(event) {
    const menu = event.currentTarget;
    if (!menu.contains(event.relatedTarget)) menu.open = false;
  }

  _closeMenuOnEscape(event) {
    const menu = event.currentTarget;
    if (event.key !== "Escape" || !menu.open) return;
    event.preventDefault();
    event.stopPropagation();
    menu.querySelector("summary").focus();
    menu.open = false;
  }

  _renderAddFile(inputId) {
    return html`
      <input id=${inputId} type="file" accept="image/*,.heic,.heif" hidden @change=${this._chooseUpload}>
      <button type="button" class="button button-primary" ?disabled=${this._busy} @click=${() => {
        const input = this.renderRoot.getElementById(inputId);
        input.value = "";
        input.click();
      }}>
        <span class="plus" aria-hidden="true"></span>Add file
      </button>`;
  }

  updated(changed) {
    if (changed.has("_notice")) {
      clearTimeout(this._noticeTimeout);
      if (this._notice) this._noticeTimeout = setTimeout(() => { this._notice = ""; }, 3500);
    }
    const dialog = this.renderRoot.querySelector(".library-dialog");
    if (dialog) {
      if (!dialog.open) {
        dialog.showModal();
      } else if (this._dialogView !== dialog.dataset.view) {
        if (!(this._dialogView === "playlist" && dialog.dataset.view === "editor")
            && !(this._dialogView === "editor" && dialog.dataset.view === "playlist")) dialog.scrollTop = 0;
        dialog.querySelector("#library-dialog-title").focus({ preventScroll: true });
      }
      this._dialogView = dialog.dataset.view;
    }
    this._updatePlaylistSort();
    this._syncDialogHistory();
  }

  _syncDialogHistory() {
    if (!this.isConnected || this._historyReturning) return;
    const { history, location } = this._navigationWindow;
    if (location.pathname !== this._navigationPath) return;
    const open = this._section === "ripples" || this.renderRoot.querySelector("dialog[open]");
    const marked = history.state?.[DIALOG_HISTORY_KEY];
    if (open && !marked) {
      // One history entry keeps Back inside the Library during frame management.
      history.pushState({ ...history.state, [DIALOG_HISTORY_KEY]: true }, "");
    } else if (!open && marked) {
      this._historyReturning = true;
      history.back();
    }
  }

  _onPopState = () => {
    const returning = this._historyReturning;
    this._historyReturning = false;
    const { history, location } = this._navigationWindow;
    if (location.pathname !== this._navigationPath) return;
    if (history.state?.[DIALOG_HISTORY_KEY]) {
      if (this._section !== "ripples" && !this.renderRoot.querySelector("dialog[open]")) {
        const state = { ...history.state };
        delete state[DIALOG_HISTORY_KEY];
        history.replaceState(state, "");
      }
      return;
    }
    if (!returning) {
      const photo = this.renderRoot.querySelector(".photo-dialog[open]");
      if (photo) {
        if (photo.classList.contains("photo-preview") ? !this._photoBusy : !this._busy) photo.close();
      } else if (this._section) {
        this._backFromSection();
      }
    }
    this._syncDialogHistory();
  };

  _dialogNavButton() {
    const back = this._draft || (this._playlist && this._section === "playlists");
    const label = back ? "Back" : "Close";
    return html`
      <button class="button button-icon" type="button" aria-label=${label} title=${label}
        ?disabled=${this._busy} @click=${this._backFromSection}>${back ? "←" : "×"}</button>`;
  }

  _dialogHeading(title) {
    return html`
      <div class="dialog-heading">
        ${this._dialogNavButton()}
        <h2 id="library-dialog-title" tabindex="-1">${title}</h2>
      </div>`;
  }

  _renderStatus() {
    return html`
      ${this._error && !this._previewImage && !this._uploadDraft
        ? html`<p class="message error" role="alert">${this._error}</p>` : nothing}
      ${!this._previewImage && !this._uploadDraft ? this._renderNotice() : nothing}
      ${this._busy && !this._busyButton && !this._deletingPreview ? html`<p class="loading" role="status">Working…</p>` : nothing}`;
  }

  _renderNotice() {
    return this._notice ? html`<div class="toast" role="status">${this._notice}</div>` : nothing;
  }

  _renderSectionDialog() {
    const view = this._adding ? "picker" : this._draft ? "editor" : this._playlist ? "playlist" : this._section;
    return html`
      <dialog class="library-dialog" data-view=${view}
        aria-labelledby="library-dialog-title"
        aria-busy=${Boolean(this._busy)} @cancel=${(event) => {
          event.preventDefault();
          this._backFromSection();
        }}>
        ${this._renderStatus()}
        ${this._renderSection()}
      </dialog>`;
  }

  render() {
    const page = this._section === "ripples" ? this._renderRipples() : this._syncing ? html`
      <main class="synchronizing">
        <div role="status">
          <span class="spinner" aria-hidden="true"></span>
          <h1>${this._syncing === "initial" ? "Loading initial data" : "Refreshing library"}</h1>
          <p>Syncing galleries, photo previews, and playlists…</p>
        </div>
      </main>` : html`
      ${this.narrow || this._frameId ? html`
        <header class="library-toolbar">
          <button class="button button-icon button-ghost" aria-label="Open sidebar" ?hidden=${!this.narrow}
            @click=${() => this.dispatchEvent(new Event("hass-toggle-menu", { bubbles: true, composed: true }))}>
            <span class="menu-icon" aria-hidden="true"></span>
          </button>
          ${this._frameId ? html`
            ${this._renderFrameMenu()}
            <div class="actions library-actions">
              ${this._renderAddFile("library-file")}
              <details class="overflow" @focusout=${this._closeMenuOnBlur} @keydown=${this._closeMenuOnEscape}>
                <summary class="button button-icon" aria-label="Library actions" title="Library actions">
                  <span class="more-icon" aria-hidden="true"></span>
                </summary>
                <div class="overflow-items">
                  <button type="button" class="button button-ghost" ?disabled=${this._busy} @click=${(event) => {
                    event.currentTarget.closest("details").open = false;
                    this._openSection("battery");
                  }}>Battery optimizations…</button>
                  <button type="button" class="button button-ghost" ?disabled=${this._busy} @click=${(event) => {
                    event.currentTarget.closest("details").open = false;
                    this._ripples = undefined;
                    this._openSection("ripples");
                    this.updateComplete.then(() => this.renderRoot.querySelector("#ripple-title")?.focus());
                    this._changeRipple("list");
                  }}>Manage ripple effects…</button>
                  <button type="button" class="button button-ghost" ?disabled=${this._busy} @click=${(event) => {
                    event.currentTarget.closest("details").open = false;
                    this._error = "";
                    this._uploadDraft = { framing: "dithered" };
                    this.updateComplete.then(() => {
                      this.renderRoot.querySelector(".upload-preview")?.showModal();
                      this._syncDialogHistory();
                    });
                  }}>Show pre-dithered file…</button>
                  <button type="button" class="button button-ghost" ?disabled=${this._busy} @click=${(event) => {
                    event.currentTarget.closest("details").open = false;
                    this._refresh();
                  }}>Refresh library</button>
                  ${this._gallery ? html`
                    <button type="button" class="button button-ghost" ?disabled=${this._busy || this._deleting}
                      @click=${(event) => {
                        event.currentTarget.closest("details").open = false;
                        this._deleting = true;
                      }}>Delete photos…</button>` : nothing}
                </div>
              </details>
            </div>` : nothing}
        </header>` : nothing}
      <main aria-label=${this._frameId ? "Library" : nothing} aria-busy=${Boolean(this._busy)}>
        ${this._section ? nothing : this._renderStatus()}
        ${this._frameId ? this._renderLibrary() : this._renderFrames()}
        ${this._section ? this._renderSectionDialog() : nothing}
        ${this._previewImage ? this._renderPhotoPreview() : nothing}
        ${this._uploadDraft ? this._renderUpload() : nothing}
      </main>`;
    return html`<link rel="stylesheet" href=${stylesheet.href}>${page}`;
  }

  _renderFrames() {
    if (this._busy) return nothing;
    return html`
      <h2>Frames</h2>
      ${this._frames.length ? html`
        <div class="collections">
          ${this._frames.map(({ id, name }) => html`
            <button type="button" class=${id === this._lastFrame ? "button recent" : "button"}
              @click=${() => this._run(() => this._selectFrame(id))}>${name}<span aria-hidden="true">›</span></button>`)}
        </div>` : html`<p class="empty">No BLOOMIN8 frames are configured.</p>`}`;
  }

  _renderSection() {
    if (this._section === "battery") return this._renderBatteryOptions();
    if (this._section === "manage-galleries") return this._renderGalleryManager();
    if (this._adding) return this._renderPicker();
    if (this._draft) return this._renderEditor();
    return this._playlist ? this._renderPlaylist() : this._renderPlaylists();
  }

  _filteredPhotos() {
    return this._gallery
      ? this._libraryImages.filter(({ path }) => path.startsWith(`/gallerys/${this._gallery}/`))
      : this._libraryImages;
  }

  _renderLibrary() {
    const photos = this._filteredPhotos();
    return html`
      ${this._canShortenIdle || this._shortPlaylists.length ? html`
        <div class="battery-banner">
          <span>Battery optimizations available</span>
          <button type="button" class="button" ?disabled=${this._busy} @click=${() => this._openSection("battery")}>Review</button>
        </div>` : nothing}
      <div class="library-layout">
        <div class="library-playlists">
          <div class="library-section-header">
            <h3>Playlists</h3>
            <button type="button" class="button button-ghost all-playlists" aria-label="View all playlists"
              ?disabled=${this._busy} @click=${() => this._openSection("playlists")}>
              View all<span class="library-chevron" aria-hidden="true"></span>
            </button>
            <button type="button" class="button new-playlist" ?disabled=${this._busy}
              @click=${() => {
                this._openSection("playlist");
                this._editPlaylist();
              }}>
              <span class="plus" aria-hidden="true"></span>New playlist
            </button>
          </div>
          ${this._playlists.length ? html`
            <div class="playlist-covers">
              ${this._playlists.map((playlist) => html`
                <button type="button" class="button button-media playlist-cover" ?disabled=${this._busy}
                  @click=${(event) => this._openPlaylist(playlist.name, event.currentTarget)}>
                  <span class="thumbnail">
                    <span class="playlist-placeholder" aria-hidden="true">♫</span>
                    ${this._thumbnail(playlist)}
                    ${this._playlistBadge(playlist.name)}
                  </span>
                  <span class="playlist-label">${playlist.name}</span>
                </button>`)}
            </div>` : this._busy ? nothing : html`<p class="empty">No playlists on this frame.</p>`}
        </div>
        <div class="library-photos">
          <div class="library-section-header">
            <h3>Photos</h3>
            ${this._deleting ? html`
              <div class="actions">
                <button type="button" class="button" ?disabled=${this._busy} @click=${this._cancelDeleteImages}>Cancel</button>
                <button type="button" class="button button-destructive" ?disabled=${this._busy || !this._selectedImages.size}
                  @click=${this._deleteImages}>Delete selected</button>
              </div>` : html`
              <div class="gallery-filter">
                <select aria-label="Gallery filter" ?disabled=${this._busy} @change=${this._setGalleryFilter}>
                  <option value="" .selected=${!this._gallery}>All galleries</option>
                  ${this._galleries.map(({ name, label = name }) => html`
                    <option value=${name} .selected=${name === this._gallery}>${label}</option>`)}
                  <option value=${MANAGE_GALLERIES}>Manage galleries…</option>
                </select>
                <span class="dropdown-chevron" aria-hidden="true"></span>
              </div>`}
          </div>
          ${this._busy && !this._libraryImages.length ? nothing : this._renderImages(photos, this._deleting ? "delete" : "gallery")}
        </div>
      </div>`;
  }

  get _idleSelect() {
    const frame = this._frames.find(({ id }) => id === this._frameId);
    return this._hass.states?.[frame?.idle_entity_id];
  }

  get _canShortenIdle() {
    const select = this._idleSelect;
    return select?.attributes.options?.includes("10 seconds")
      && select.attributes.options.includes(select.state) && select.state !== "10 seconds";
  }

  get _shortPlaylists() {
    return this._playlists.filter(({ shortest_duration }) =>
      Number.isFinite(shortest_duration) && shortest_duration < SECONDS_PER_HOUR);
  }

  _setRipples(state) {
    this._ripples = { ...state, current: state.current || null };
    this._rippleChoice = this._ripples.current;
  }

  _changeRipple(operation, name, button) {
    if (operation === "delete" && !window.confirm(`Delete “${name}” from this frame?`)) return;
    this._run(async () => {
      const action = name === undefined ? { operation } : { operation, name };
      this._setRipples(await this._call("ripples", { action }));
    }, button);
  }

  _uploadRipple(event) {
    const input = event.currentTarget;
    const file = input.files[0];
    input.value = "";
    if (!file) return;
    const name = file.name.replace(/(?:\.bin(?:\.gz)?|\.gz)$/i, "");
    const replace = this._ripples.items.some((item) => item.name === name);
    if (replace && !window.confirm(`Replace “${name}” on this frame?`)) return;
    const body = new FormData();
    body.set("file", file);
    body.set("replace", String(replace));
    this._run(async () => {
      const response = await this._hass.fetchWithAuth(
        `/api/${DOMAIN}/${encodeURIComponent(this._frameId)}/ripple`, { method: "POST", body },
      );
      if (!response.ok) throw new Error(await response.text() || "The effect could not be uploaded.");
      this._setRipples(await response.json());
      this._notice = "Ripple effect uploaded.";
    }, this.renderRoot.getElementById("add-ripple"));
  }

  _closeRipplePreview() {
    if (this._ripplePreview?.url) URL.revokeObjectURL(this._ripplePreview.url);
    this._ripplePreview = undefined;
  }

  async _toggleRipplePreview(key, preset) {
    const wasOpen = this._ripplePreview?.key === key;
    this._closeRipplePreview();
    if (wasOpen) return;
    const preview = { key, loading: Boolean(preset) };
    this._ripplePreview = preview;
    if (!preset) return;

    const asset = new URL(`./ripple-previews/${encodeURIComponent(preset)}.webp`, import.meta.url);
    asset.search = new URL(import.meta.url).search;
    try {
      const response = await fetch(asset, { cache: "force-cache" });
      if (!response.ok) throw new Error("Preview unavailable");
      const blob = await response.blob();
      if (this._ripplePreview === preview) {
        // A fresh image URL starts a new animation timeline with the cached bytes.
        this._ripplePreview = { key, url: URL.createObjectURL(blob) };
      }
    } catch {
      if (this._ripplePreview === preview) this._ripplePreview = { key };
    }
  }

  _ripplePreviewButton(key, title, preset) {
    const open = this._ripplePreview?.key === key;
    return html`<button type="button" class="button" aria-expanded=${String(open)}
      aria-label=${`${open ? "Hide" : "Show"} preview for ${title}`}
      @click=${() => this._toggleRipplePreview(key, preset)}>${open ? "Hide preview" : "Preview"}</button>`;
  }

  _renderRipplePreview(key, title) {
    const preview = this._ripplePreview;
    if (preview?.key !== key) return nothing;
    return html`<div class="ripple-preview">
      ${preview.url
        ? html`<img src=${preview.url} alt=${`${title} ripple animation`}
            @error=${() => {
              if (this._ripplePreview === preview) {
                URL.revokeObjectURL(preview.url);
                this._ripplePreview = { key };
              }
            }}>`
        : html`<p role="status">${preview.loading ? "Loading preview…" : "No preview available."}</p>`}
    </div>`;
  }

  _renderRipples() {
    const state = this._ripples;
    const catalog = state?.catalog;
    const options = [{ name: null }, ...(state?.items ?? [])];
    if (state?.current && !options.some(({ name }) => name === state.current)) {
      options.push({ name: state.current, removable: false });
    }
    return html`
      <main class="ripple-manager" aria-labelledby="ripple-title">
        <header class="ripple-toolbar">
          <div class="dialog-heading">
            <button type="button" class="button button-icon" aria-label="Back to Library" ?disabled=${this._busy}
              @click=${this._backFromSection}>←</button>
            <h1 id="ripple-title" tabindex="-1">Ripple effects</h1>
          </div>
          ${state ? html`<button type="button" class="button button-primary" ?disabled=${this._busy || this._rippleChoice === state.current}
            @click=${(event) => this._changeRipple("activate", this._rippleChoice, event.currentTarget)}>Save active</button>` : nothing}
        </header>
        ${this._renderStatus()}
        ${state ? html`<div class="ripple-columns">
          <section>
            <h2>Installed effects</h2>
            <div class="ripple-list" role="radiogroup" aria-label="Active ripple effect">
              ${options.map(({ name, builtin, removable }) => {
                const preset = catalog && Object.hasOwn(catalog.names, name) ? catalog.names[name] : undefined;
                const author = builtin || name === "Logo_Ripple" ? "BLOOMIN8" : preset ? catalog.author : undefined;
                const title = preset ? preset.replaceAll("_", " ") : name ?? "Off";
                const key = `installed:${name}`;
                return html`<div class="ripple-item">
                  <div class="ripple-row">
                    <label>
                      <input type="radio" name="ripple" .checked=${this._rippleChoice === name} ?disabled=${this._busy}
                        @change=${() => { this._rippleChoice = name; }}>
                      <span class="ripple-caption">${title}
                        ${author ? html`<small>by ${author}${preset && catalog.untested ? " · Untested" : ""}</small>` : nothing}
                      </span>
                    </label>
                    ${name ? this._ripplePreviewButton(key, title, preset) : nothing}
                    ${name && !builtin && removable !== false ? html`
                      <button type="button" class="button button-icon button-ghost ripple-delete" aria-label=${`Delete ${name}`}
                        title=${`Delete ${name}`} ?disabled=${this._busy}
                        @click=${(event) => this._changeRipple("delete", name, event.currentTarget)}>
                        <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor"
                          stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">
                          <path d="M3 6h18M9 6V4h6v2m4 0-1 14H6L5 6m5 4v6m4-6v6"/>
                        </svg>
                      </button>` : nothing}
                  </div>
                  ${this._renderRipplePreview(key, title)}
                </div>`;
              })}
            </div>
          </section>
          <section class="preset-catalog">
            <div class="section-header">
              <h2>${catalog ? "Community presets" : "Add effects"}</h2>
              <input type="file" id="ripple-file" hidden accept=".bin,.gz" @change=${this._uploadRipple}>
              <button type="button" class="button" id="add-ripple" ?disabled=${this._busy}
                @click=${() => this.renderRoot.getElementById("ripple-file").click()}><span aria-hidden="true">＋</span>Add from file</button>
            </div>
            ${catalog ? html`
              ${catalog.untested ? html`<p>Untested on the 10″ Canvas.
                <a href="https://github.com/balloob/bloomin8-home-assistant/issues/4" target="_blank" rel="noopener noreferrer">Report your results ↗</a></p>` : nothing}
              <div class="ripple-list">
                ${Object.entries(catalog.names).map(([id, title]) => {
                  const installed = options.some(({ name }) => name === id);
                  const label = title.replaceAll("_", " ");
                  const key = `catalog:${id}`;
                  return html`<div class="ripple-item">
                    <div class="ripple-row">
                      <span class="ripple-caption">${label}<small>by ${catalog.author}</small></span>
                      ${this._ripplePreviewButton(key, label, title)}
                      <button type="button" class="button" ?disabled=${this._busy || installed}
                        aria-label=${`${installed ? "Installed" : "Install"} ${label}`}
                        @click=${(event) => this._changeRipple("install", id, event.currentTarget)}>${installed ? "Installed" : "Install"}</button>
                    </div>
                    ${this._renderRipplePreview(key, label)}
                  </div>`;
                })}
              </div>` : nothing}
          </section>
        </div>` : nothing}
      </main>`;
  }

  _renderBatteryOptions() {
    const idle = this._idleSelect;
    const active = this._playlists.find(({ name }) => name === this._activePlaylist);
    const longInterval = Number.isFinite(active?.shortest_duration) && active.shortest_duration >= SECONDS_PER_HOUR;
    return html`
      <section class="battery-options">
        ${this._dialogHeading("Battery optimizations")}
        <div>
          <h3>Time awake after activity</h3>
          ${this._canShortenIdle ? html`
            <p>The current setting is ${idle.state}. If you manage this frame with Home Assistant, choose 10 seconds. Home Assistant keeps it awake during library sync.</p>
            <button type="button" class="button" ?disabled=${this._busy} @click=${(event) => this._run(async () => {
              await this._hass.callService("select", "select_option", { option: "10 seconds" }, { entity_id: idle.entity_id });
              this._notice = "Idle timeout updated.";
            }, event.currentTarget)}>Set to 10 seconds</button>` : html`
            ${idle?.state === "10 seconds"
              ? html`<p><span class="battery-check" aria-hidden="true">✓</span> The idle timeout is already 10 seconds.</p>`
              : html`<p>The idle timeout setting is unavailable.</p>`}`}
        </div>
        <div>
          <h3>Photo changes</h3>
          ${this._singlePhoto ? html`<p><span class="battery-check" aria-hidden="true">✓</span> Showing a single photo. No playlist wake-ups are scheduled.</p>` : nothing}
          ${longInterval ? html`<p><span class="battery-check" aria-hidden="true">✓</span> ${active.name} keeps each photo on screen for at least an hour. Longer intervals let the frame sleep between changes.</p>` : nothing}
          ${this._shortPlaylists.length ? html`
            <p>These saved playlists show some photos for less than an hour. Try 3 hours per photo to wake the frame less often.</p>
            ${this._shortPlaylists.map(({ name }) => html`
              <button type="button" class="button" ?disabled=${this._busy} @click=${(event) => this._run(async () => {
                this._playlist = await this._call("playlists", { name });
                this._section = "playlist";
                this._editPlaylist(this._playlist, name);
              }, event.currentTarget)}>Edit ${name}</button>`)}
          ` : this._singlePhoto || longInterval ? nothing : html`<p>No short intervals found in the saved playlists.</p>`}
        </div>
      </section>`;
  }

  _renderGalleryManager() {
    const gallery = this._galleries.find(({ name }) => name === this._managedGallery);
    return html`
      <section>
        ${this._dialogHeading("Manage galleries")}
        ${gallery ? html`
          <label class="gallery-field">Gallery
            <select ?disabled=${this._busy} @change=${(event) => { this._managedGallery = event.target.value; }}>
              ${this._galleries.map(({ name, label = name }) => html`
                <option value=${name} .selected=${name === gallery.name}>${label}</option>`)}
            </select>
          </label>
          <form class="manage-gallery-form" @submit=${this._renameGallery}>
            <label class="gallery-field">Name in Home Assistant
              <input name="label" .value=${gallery.label ?? gallery.name} required ?disabled=${this._busy}>
            </label>
            <div class="actions">
              <button type="button" class="button button-destructive" ?disabled=${this._busy}
                @click=${this._deleteGallery}>Delete gallery</button>
              <button type="submit" class="button button-primary" ?disabled=${this._busy}>Rename</button>
            </div>
          </form>` : html`<p class="empty">No galleries.</p>`}
      </section>`;
  }

  _renderPhotoPlaylistPicker() {
    const target = this._playlistChoices.find(({ name }) => name === this._playlistTarget);
    return html`
      <form class="photo-playlist-picker" @submit=${this._addPreviewToPlaylist}>
        ${this._playlistChoices.length ? html`
          <div class="upload-field">
            <label for="photo-playlist-target">Playlist</label>
            <select id="photo-playlist-target" ?disabled=${this._busy || !target} @change=${(event) => { this._playlistTarget = event.target.value; }}>
              ${this._playlistChoices.map(({ name, included }) => html`
                <option .value=${name} ?disabled=${included} .selected=${name === this._playlistTarget}>
                  ${name}${included ? " (already added)" : ""}
                </option>`)}
            </select>
          </div>
          ${target?.type === "time" ? html`<label class="upload-field">Time to show photo
            <input type="time" name="time" required ?disabled=${this._busy}>
          </label>` : nothing}
          ${!target ? html`<p>This photo is already in every playlist.</p>` : nothing}
        ` : html`<p>${this._playlists.length ? "Refresh the library to load your playlists." : "No saved playlists on this frame."}</p>`}
        <div class="actions">
          <button type="button" class="button" ?disabled=${this._busy} @click=${() => {
            this._playlistChoices = undefined;
            this._error = "";
          }}>Cancel</button>
          ${target ? html`<button class="button button-primary" type="submit" ?disabled=${this._busy}>Add</button>` : nothing}
          ${!this._playlists.length ? html`<button type="button" class="button button-primary" @click=${(event) => {
            const photo = this._previewImage;
            event.currentTarget.closest("dialog").close();
            this._openSection("playlists");
            this._editPlaylist({ list: [{ ...photo, name: photo.path }] });
            this._dirty = true;
          }}>Create playlist</button>` : nothing}
        </div>
      </form>`;
  }

  _renderPhotoPreview() {
    const preview = this._previewImage;
    return html`
      <dialog class="photo-dialog photo-preview" aria-label="Photo preview"
        @touchstart=${this._startPreviewSwipe} @touchend=${this._endPreviewSwipe}
        @touchcancel=${() => { this._previewTouch = undefined; }}
        @close=${() => {
          this._photoBackdropStart = false;
          this._previewTouch = undefined;
          this._previewPlaylist = undefined;
          this._previewPhotos = undefined;
          this._playlistChoices = undefined;
          this._previewImage = undefined;
          this._error = "";
        }}
        @cancel=${(event) => { if (this._photoBusy) event.preventDefault(); }}
        @pointerdown=${(event) => {
          this._photoBackdropStart = event.button === 0 && event.isPrimary
            && event.target === event.currentTarget && !this._photoBusy;
        }}
        @pointercancel=${() => { this._photoBackdropStart = false; }}
        @click=${this._closePhotoFromBackdrop}>
        ${this._deletingPreview ? nothing : html`
          <div class="section-header">
            <button type="button" class="button button-icon" aria-label="Close preview" ?disabled=${this._photoBusy}
              @click=${(event) => event.currentTarget.closest("dialog").close()}>×</button>
            ${this._playlistChoices ? nothing : html`
              <div class="actions">
                ${this._previewPlaylist ? nothing : html`
                  <button type="button" class="button button-primary button-icon" title="Send to canvas" aria-label="Send to canvas"
                    ?disabled=${this._playbackBusy || preview.loading} @click=${this._sendPhoto}>
                    <span class="play-icon" aria-hidden="true"></span>
                  </button>
                  <button type="button" class="button button-icon" aria-label="Add to playlist" title="Add to playlist"
                    ?disabled=${this._busy} @click=${this._choosePhotoPlaylist}>
                    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"
                      stroke-linecap="round" aria-hidden="true"><path d="M3 6h15M3 12h9M3 18h7M18 13v8m-4-4h8"></path></svg>
                  </button>`}
                <details class="overflow photo-menu" @focusout=${this._closeMenuOnBlur} @keydown=${this._closeMenuOnEscape}>
                  <summary class="button button-icon" aria-label="Photo actions" title="Photo actions"
                    aria-disabled=${Boolean(this._photoBusy)} @click=${(e) => { if (this._photoBusy) e.preventDefault(); }}>
                    <span class="more-icon" aria-hidden="true"></span>
                  </summary>
                  <div class="overflow-items">
                    ${this._previewPlaylist ? html`
                      <button type="button" class="button button-ghost" ?disabled=${this._busy}
                        @click=${this._choosePhotoPlaylist}>Add to playlist</button>
                      <button type="button" class="button button-ghost" ?disabled=${this._playbackBusy || preview.loading}
                        @click=${this._sendPhoto}>Send to canvas</button>` : nothing}
                    <button type="button" class="button button-ghost button-destructive" ?disabled=${this._busy}
                      @click=${this._deletePreviewPhoto}>Delete photo…</button>
                  </div>
                </details>
              </div>`}
          </div>`}
        ${preview.thumbnail ? html`
          <img src=${preview.thumbnail} alt="Selected photo" @error=${() => {
            if (this._previewImage !== preview) return;
            if (preview.retried) this._previewImage = { ...preview, thumbnail: null };
            else this._retryPreview(false);
          }}>
        ` : preview.loading && !preview.manualRetry ? html`<p class="empty" role="status">Fetching photo…</p>` : html`
          <p class="empty">${preview.loading ? "Fetching photo…" : "Preview unavailable."}</p>
          ${this._deletingPreview ? nothing : html`
            <button type="button" class="button" ?disabled=${this._busy || preview.loading} aria-busy=${Boolean(preview.loading)}
              @click=${() => this._retryPreview(true)}>Retry preview</button>`}`}
        ${this._error ? html`<p class="message error" role="alert">${this._error}</p>` : nothing}
        ${this._deletingPreview ? html`
          <div class="photo-delete-progress" role="status">
            <span class="spinner button-spinner" aria-hidden="true"></span>Deleting…
          </div>` : this._playlistChoices ? this._renderPhotoPlaylistPicker() : this._previewPlaylist ? html`
          <div class="photo-preview-actions">
            <button type="button" class="button button-destructive remove-from-playlist" ?disabled=${this._busy}
              @click=${this._removePreviewFromPlaylist}>Remove photo from playlist</button>
            <button type="button" class="button button-primary" ?disabled=${this._playbackBusy || preview.loading}
              @click=${(event) => this._sendPhoto(event, this._previewPlaylist)}>Play from this photo</button>
          </div>` : nothing}
        ${this._renderNotice()}
      </dialog>`;
  }

  _renderUpload() {
    const draft = this._uploadDraft;
    const dithered = draft.framing === "dithered";
    const screen = this._frames.find(({ id }) => id === this._frameId).screen ?? {
      width: 1200, height: 1600, orientation: "portrait", fill_mode: "auto", contain_color: "white",
    };
    const landscape = screen.orientation === "landscape";
    const ratio = landscape ? screen.height / screen.width : screen.width / screen.height;
    const galleries = this._galleries.length ? this._galleries : [{ name: draft.gallery }];
    const fit = draft.framing === "cover" || (draft.framing === "default" &&
      (screen.fill_mode === "cover" || (screen.fill_mode === "auto" && (draft.aspect > 1) === landscape)))
      ? "cover" : "contain";
    const crop = draft.framing === "cover" && draft.aspect && !draft.previewFailed ? draft.crop : undefined;
    let cropStyle = nothing;
    if (crop) {
      const relativeAspect = draft.aspect / ratio;
      const width = Math.max(1, relativeAspect) * crop.zoom;
      const height = Math.max(1, 1 / relativeAspect) * crop.zoom;
      cropStyle = `width:${width * 100}%;height:${height * 100}%;left:${(0.5 - crop.x * width) * 100}%;top:${(0.5 - crop.y * height) * 100}%`;
    }
    return html`
      <dialog class="photo-dialog upload-preview" aria-labelledby="upload-title"
        @close=${this._closeUpload} @cancel=${(event) => { if (this._busy) event.preventDefault(); }}>
        <h2 id="upload-title">${dithered ? "Show pre-dithered file" : "Add photo"}</h2>
        ${dithered ? html`<p class="message">A pre-dithered file contains pixels already converted to your frame’s colors and resolution. The canvas displays it immediately and stores it separately from your galleries.</p>
          <p><a href="https://bloomin8.readme.io/reference/post_image-dataupload" target="_blank" rel="noopener noreferrer">BLOOMIN8 file format reference</a></p>
          <input type="file" id="dithered-file" accept=".bin,.dat,.raw,.imgdata,application/octet-stream" hidden @change=${this._chooseUpload}>
          ${draft.file ? html`<p class="message">${draft.file.name}</p>` : nothing}` : html`
          ${!this._gallery ? html`
            <div class="upload-field">
              <label for="upload-gallery">Gallery</label>
              <select id="upload-gallery" ?disabled=${this._busy}
                @change=${(event) => { this._uploadDraft = { ...draft, gallery: event.target.value }; }}>
                ${galleries.map(({ name, label = name }) => html`
                  <option value=${name} .selected=${name === draft.gallery}>${label}</option>`)}
              </select>
            </div>` : nothing}
          <label class="upload-field">
            Framing
            <select .value=${draft.framing} ?disabled=${this._busy}
              @change=${(event) => { this._uploadDraft = { ...draft, framing: event.target.value }; }}>
              <option value="cover">Crop to fill canvas</option>
              <option value="default">Use canvas settings</option>
              <option value="original">Keep framing of already-edited photo</option>
            </select>
          </label>`}
        ${draft.url ? html`<div class=${draft.framing === "original" ? "upload-original" : crop ? "upload-canvas upload-crop" : "upload-canvas"}
          ?hidden=${draft.previewFailed}
          style=${`--canvas-ratio:${ratio};--image-fit:${fit};--canvas-color:${screen.contain_color}`}
          @pointerdown=${crop ? this._startCrop : nothing}
          @pointermove=${crop ? (event) => this._dragCrop(event, ratio) : nothing}
          @lostpointercapture=${(event) => this._cropPointers.delete(event.pointerId)}>
          <img src=${draft.url} alt="Selected photo" style=${cropStyle} draggable="false"
            @load=${(event) => {
              if (this._uploadDraft?.url !== draft.url) return;
              const { naturalWidth, naturalHeight } = event.currentTarget;
              this._uploadDraft = { ...this._uploadDraft, aspect: naturalWidth / naturalHeight };
            }}
            @error=${() => this._retryUploadPreview(draft)}>
        </div>` : draft.reading ? html`<p role="status">Reading file…</p>` : nothing}
        ${crop ? html`
          <label class="crop-zoom">Zoom
            <input type="range" min="1" max=${MAX_CROP_ZOOM} step="any" .value=${String(crop.zoom)}
              ?disabled=${this._busy} @input=${(event) => this._adjustCrop(ratio, event.target.valueAsNumber)}>
          </label>` : nothing}
        ${draft.previewFailed ? html`<p class="message">Your browser could not preview this file. You can still try uploading it.</p>` : nothing}
        ${this._error ? html`<p class="message error" role="alert">${this._error}</p>` : nothing}
        <div class="actions">
          <button type="button" class="button" ?disabled=${this._busy} @click=${(event) => event.currentTarget.closest("dialog").close()}>Cancel</button>
          ${dithered && !draft.file ? html`
            <button type="button" class="button button-primary" @click=${() => this.renderRoot.getElementById("dithered-file").click()}>Choose file…</button>
          ` : html`<button type="button" class="button button-primary" ?disabled=${this._busy || !draft.ready} @click=${this._upload}>${dithered ? "Show on canvas" : "Upload photo"}</button>`}
        </div>
      </dialog>`;
  }

  _renderPicker() {
    const images = this._pickerFilter
      ? this._libraryImages.filter(({ path }) => path.split("/")[2] === this._pickerFilter)
      : this._libraryImages;
    return html`
      <div class="section-header">
        ${this._dialogHeading("Add photos")}
        <div class="actions">
          ${this._pickerChanges.size ? html`
            <button type="button" class="button button-primary" ?disabled=${this._busy} @click=${this._applyPicker}>Add</button>
          ` : html`
            <select aria-label="Filter by gallery" ?disabled=${this._busy}
              @change=${(e) => { this._pickerFilter = e.target.value; }}>
              <option value="" .selected=${!this._pickerFilter}>All galleries</option>
              ${this._galleries.map(({ name, label = name }) => html`
                <option value=${name} .selected=${name === this._pickerFilter}>${label}</option>`)}
            </select>`}
        </div>
      </div>
      ${this._renderImages(images, "picker")}`;
  }

  _thumbnail(image) {
    return image.thumbnail
      ? html`<img src=${image.thumbnail} alt="" loading="lazy" draggable="false"
          @load=${(event) => { event.currentTarget.hidden = false; }}
          @error=${(event) => { event.currentTarget.hidden = true; }}>`
      : nothing;
  }

  _photoStatus(status) {
    return html`
      <span class="playback-badge photo-status" role="img" aria-label=${status}>
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"
          aria-hidden="true"><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12Z"></path><circle cx="12" cy="12" r="3"></circle></svg>
      </span>`;
  }

  _renderImages(images, mode) {
    if (!images.length) return html`<p class="empty">No photos.</p>`;
    const scheduled = mode === "playlist" && this._playlist.type === "time";
    const picked = mode === "picker" ? new Set(this._draft.items.map(({ name }) => name)) : undefined;
    return html`
      <div class="image-grid ${mode === "playlist" ? "playlist-grid" : ""} ${scheduled ? "schedule-list" : ""}">
        ${images.map((image, index) => {
          const selected = mode === "delete" && this._selectedImages.has(image.path);
          const current = image.path && image.path === this._currentPhoto;
          const status = this._estimatedPhoto ? "Active photo" : "Now showing";
          return html`
            <article class=${selected ? "image selected" : "image"}>
              ${current ? this._photoStatus(status) : nothing}
              ${mode === "delete" || picked ? html`
                <label class="thumbnail selectable ${picked ? "photo-choice" : ""}">
                  ${this._thumbnail(image)}
                  <input type="checkbox" aria-label=${`Select photo ${index + 1}`}
                    .checked=${picked ? picked.has(image.path) || this._pickerChanges.has(image.path) : selected}
                    ?disabled=${this._busy || picked?.has(image.path)}
                    @change=${(e) => picked
                      ? this._pickPhoto(image, e.target.checked)
                      : this._selectImage(image.path, e.target.checked)}>
                </label>` : image.path ? html`
                <button type="button" class="button button-media thumbnail photo-preview-trigger" aria-label=${`Preview photo ${index + 1}`}
                  title=${current ? status : nothing} aria-description=${current ? status : nothing}
                  ?disabled=${this._busy} @click=${() => this._previewPhoto(image, images, mode === "playlist" ? this._playlist : undefined)}>${this._thumbnail(image)}</button>
              ` : html`<div class="thumbnail">${this._thumbnail(image)}</div>`}
              ${scheduled ? html`<time>${image.time}</time>` : nothing}
            </article>`;
        })}
      </div>`;
  }

  _playlistBadge(name) {
    return name === this._activePlaylist
      ? html`<span class="playback-badge" title="Last reported by the frame">Active</span>`
      : nothing;
  }

  _renderPlaylists() {
    return html`
      <section>
        <div class="section-header">
          ${this._dialogHeading("Playlists")}
          <button type="button" class="button button-primary" ?disabled=${this._busy} @click=${() => this._editPlaylist()}>New playlist</button>
        </div>
        ${this._playlists.length ? html`
          <div class="collections">
            ${this._playlists.map(({ name, thumbnails = [] }) => html`
              <button type="button" class="button playlist-row" ?disabled=${this._busy} @click=${(event) => this._openPlaylist(name, event.currentTarget)}>
                <span class="playlist-row-content">
                  <span>${name} ${this._playlistBadge(name)}</span>
                  ${thumbnails.length ? html`<span class="playlist-samples">
                    ${thumbnails.map((url) => html`<img src=${url} alt="" loading="lazy">`)}
                  </span>` : nothing}
                </span>
                <span class="library-chevron" aria-hidden="true"></span>
              </button>`)}
          </div>` : html`<p class="empty">Create a playlist or refresh the library to load playlists from the frame.</p>`}
      </section>`;
  }

  _editTiming() {
    const { type, hours, items } = this._draft;
    let summary = "Time of day";
    if (type === "duration") {
      const seconds = items[0]?.duration ?? DEFAULT_DURATION;
      const uniform = hours !== "" || items.every(item => (item.duration ?? DEFAULT_DURATION) === seconds);
      const value = hours === "" ? seconds / SECONDS_PER_HOUR : Number(hours);
      const interval = uniform
        ? `${value.toLocaleString(undefined, { maximumSignificantDigits: 4 })} ${value === 1 ? "hour" : "hours"} per photo`
        : "Varies by photo";
      summary = `Fixed duration · ${interval}`;
    }
    return html`
      <button type="button" class="button button-ghost playlist-timing" title="Playlist settings"
        ?disabled=${this._busy || Boolean(this._playlistRemoval)} aria-expanded=${this._playlistSettings && !this._playlistRemoval ? "true" : "false"}
        aria-controls="playlist-settings" @click=${() => {
          if (this._playlistSettings && !this.renderRoot.querySelector("#playlist-editor").reportValidity()) return;
          this._playlistSettings = !this._playlistSettings;
        }}>
        ${summary}<span class="frame-chevron" aria-hidden="true"></span>
      </button>`;
  }

  _playlistHeading(title) {
    return html`
      <header class="playlist-heading">
        <h2 id="library-dialog-title" tabindex="-1" aria-label=${this._draft ? title : nothing}>
          ${this._draft ? html`<input class="playlist-name" aria-label="Playlist name" form="playlist-editor"
            required placeholder="New playlist" .value=${this._draft.name} ?disabled=${this._busy || Boolean(this._playlistRemoval)}
            aria-invalid=${Boolean(this._playlistNameConflict || this._playlistNameHasSpaces)}
            aria-describedby=${this._playlistNameHasSpaces ? "name-spaces" : this._playlistNameConflict ? "name-conflict" : nothing}
            @input=${(e) => {
              this._playlistNameConflict = false;
              this._changeDraft({ name: e.target.value });
            }}>` : title}
        </h2>
        ${this._draft && this._playlistNameConflict ? html`
          <p class="error" id="name-conflict" role="alert">A playlist already uses that name. Choose another name.</p>` : nothing}
        ${this._playlistNameHasSpaces ? html`
          <small class="error" id="name-spaces">Playlist names cannot contain spaces. Use a hyphen or underscore.</small>` : nothing}
        ${this._draft ? this._editTiming() : title === this._activePlaylist ? html`
          <div class="playlist-playback">
            <span class="playlist-active">Active</span>
            ${this._canAdvance ? html`
              <button type="button" class="button button-icon" title="Next photo" aria-label="Next photo" ?disabled=${this._playbackBusy}
                aria-busy=${this._advancingFrames.includes(this._frameId)} @click=${this._nextPhoto}>
                <span class="next-icon" aria-hidden="true"></span>
              </button>` : nothing}
          </div>` : nothing}
      </header>`;
  }

  _renderPlaylist() {
    const { name, list } = this._playlist;
    return html`
      <section>
        <div class="section-header">
          ${this._dialogNavButton()}
          <div class="actions">
            <button type="button" class="button button-primary button-icon" aria-label="Play playlist" title="Play playlist" ?disabled=${this._playbackBusy}
              @click=${(event) => this._play(event.currentTarget, "show_playlist", { name }, "Playlist started.")}>
              <span class="play-icon" aria-hidden="true"></span>
            </button>
            <button type="button" class="button button-icon" aria-label="Edit playlist" title="Edit playlist" ?disabled=${this._busy || !list}
              @click=${() => this._editPlaylist(this._playlist, name)}>
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"
                stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                <path d="m15 5 4 4M3 21l5-1L21 7a2.8 2.8 0 0 0-4-4L4 16z"></path>
              </svg>
            </button>
            <details class="overflow" @focusout=${this._closeMenuOnBlur} @keydown=${this._closeMenuOnEscape}>
              <summary class="button button-icon" aria-label="Playlist actions" title="Playlist actions">
                <span class="more-icon" aria-hidden="true"></span>
              </summary>
              <div class="overflow-items">
                <button type="button" class="button button-ghost" ?disabled=${this._busy || !list}
                  @click=${this._duplicatePlaylist}>Duplicate playlist</button>
                <button type="button" class="button button-ghost button-destructive" ?disabled=${this._busy}
                  @click=${this._deletePlaylist}>Delete playlist…</button>
              </div>
            </details>
          </div>
        </div>
        ${this._playlistHeading(name)}
        ${list ? this._renderImages(this._playlist.type === "time" ? scheduleOrder(list) : list, "playlist")
          : html`<p class="empty">The frame lists this playlist but could not return its photos. Refresh the library to try again.</p>`}
      </section>`;
  }

  _renderEditor() {
    const draft = this._draft;
    const removal = this._playlistRemoval;
    const sortable = !removal && draft.type !== "time" && draft.items.length > 1;
    return html`
      <section>
        <div class="section-header">
          ${this._dialogNavButton()}
          <div class="actions">
            ${removal ? html`
              <button type="button" class="button" @click=${() => { this._playlistRemoval = undefined; }}>Cancel</button>
              <button type="button" class="button button-destructive" ?disabled=${!removal.size}
                @click=${this._removePlaylistPhotos}>Remove selected</button>
            ` : html`
              <button type="submit" class="button button-primary" form="playlist-editor" ?disabled=${this._busy || !draft.name.trim() || this._playlistNameHasSpaces}>Save</button>
              <button type="button" class="button button-icon" title="Add photos" aria-label="Add photos"
                ?disabled=${this._busy} @click=${this._addImages}><span class="plus" aria-hidden="true"></span></button>
              <button type="button" class="button button-icon" title="Remove photos" aria-label="Remove photos"
                ?disabled=${this._busy || !draft.items.length} @click=${() => { this._playlistRemoval = new Set(); }}>
                <span aria-hidden="true">−</span>
              </button>`}
          </div>
        </div>
        ${this._playlistHeading(draft.name.trim() || "New playlist")}
        <form id="playlist-editor" @submit=${this._savePlaylist}>
          <fieldset ?disabled=${this._busy}>
            ${removal || !this._playlistSettings ? nothing : html`<div class="settings" id="playlist-settings">
              <label>Playback mode
                <select .value=${draft.type} @change=${(e) => this._changeDraft({ type: e.target.value })}>
                  <option value="duration">Fixed duration</option>
                  <option value="time" .selected=${draft.type === "time"}>Time of day</option>
                </select>
              </label>
              ${draft.type === "time" ? nothing : html`
                <label>Hours per photo
                  <input type="number" min="0" step="any" placeholder="Keep current"
                    .value=${draft.hours} @input=${(e) => this._changeDraft({ hours: e.target.value })}>
                </label>`}
            </div>`}
            ${draft.items.length ? html`
              <ol class="image-grid playlist-grid ${draft.type === "time" ? "schedule-list" : ""} ${sortable ? "playlist-sortable" : ""}" aria-label="Playlist photos">
                ${repeat(draft.items, item => item, (item, index) => this._renderPlaylistTile(item, index))}
              </ol>
              ${sortable ? html`<p class="playlist-reorder-hint">Hold and drag a photo to reorder.</p>` : nothing}` : html`<p class="empty">Choose photos to build this playlist.</p>`}
          </fieldset>
        </form>
      </section>`;
  }

  _renderPlaylistTile(item, index) {
    const removal = this._playlistRemoval;
    return html`
      <li class=${removal?.has(index) ? "image selected" : "image"}>
        ${item.name && item.name === this._currentPhoto ? this._photoStatus(this._estimatedPhoto ? "Active photo" : "Now showing") : nothing}
        ${removal ? html`
          <label class="thumbnail selectable photo-choice">
            ${this._thumbnail(item)}
            <input type="checkbox" aria-label=${`Select photo ${index + 1}`} .checked=${removal.has(index)}
              @change=${(event) => {
                const selected = new Set(this._playlistRemoval);
                if (event.target.checked) selected.add(index);
                else selected.delete(index);
                this._playlistRemoval = selected;
              }}>
          </label>` : this._draft.type === "time" ? html`
          <div class="thumbnail">${this._thumbnail(item)}</div>` : html`
          <button type="button" class="button button-media thumbnail playlist-tile" aria-label=${`Photo ${index + 1}`}
            title="Drag to reorder or use Alt and the arrow keys"
            aria-keyshortcuts="Alt+ArrowLeft Alt+ArrowRight Alt+ArrowUp Alt+ArrowDown"
            @keydown=${(event) => this._reorderFromKeyboard(event, index)}>${this._thumbnail(item)}</button>`}
        ${this._draft.type === "time" ? removal ? html`<time>${item.time || "00:00:00"}</time>` : html`
          <input type="time" step="1" required aria-label=${`Show photo ${index + 1} at`}
            .value=${item.time ?? "00:00:00"}
            @input=${(e) => {
              const time = e.target.value;
              item.time = time.length === 5 ? time + ":00" : time;
              this._dirty = true;
            }}
            @keydown=${(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                e.currentTarget.blur();
              }
            }}
            @blur=${(e) => {
              if (e.currentTarget.validity.valid && this._draft?.type === "time") {
                this._draft = { ...this._draft, items: scheduleOrder(this._draft.items) };
              }
            }}>` : nothing}
      </li>`;
  }
}

customElements.define("bloomin8-library-panel", Bloomin8LibraryPanel);
