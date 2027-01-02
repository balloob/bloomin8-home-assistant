import { LitElement, html, nothing, svg } from "https://cdn.jsdelivr.net/npm/lit@3.3.1/+esm";
import { repeat } from "https://cdn.jsdelivr.net/npm/lit@3.3.1/directives/repeat.js/+esm";
import Sortable from "https://cdn.jsdelivr.net/npm/sortablejs@1.15.7/modular/sortable.esm.js";

const DOMAIN = "bloomin8_eink_canvas";
const DIALOG_HISTORY_KEY = "bloomin8Dialog";
const NEXT_TRACK = 32;
const SECONDS_PER_HOUR = 60 * 60;
const DEFAULT_DURATION = 3 * SECONDS_PER_HOUR;
const MAX_CROP_ZOOM = 4;
const CREATE_NEW = "/create";
const stylesheet = new URL("./panel.css", import.meta.url);
stylesheet.search = new URL(import.meta.url).search;
document.fonts.add(new FontFace(
  "BLOOMIN8 Geist",
  'url("https://cdn.jsdelivr.net/npm/geist@1.9.2/dist/fonts/geist-sans/Geist-Variable.woff2")',
  { weight: "100 900", display: "swap" },
));

function requestError(error) {
  // Home Assistant can reject a WebSocket request with the full result envelope.
  const detail = error?.error ?? error;
  const message = typeof detail === "string" ? detail : detail?.message;
  if (typeof message === "string" && message.trim() && message !== "[object Object]") return message;
  return "Home Assistant could not complete the request. Try again.";
}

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
    _newGallery: { state: true },
    _libraryImages: { state: true },
    _photoSelection: { state: true },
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
    _currentArtwork: { state: true },
    _estimatedPhoto: { state: true },
    _following: { state: true },
    _collectionError: { state: true },
    _savingTo: { state: true },
    _collections: { state: true },
    _collectionPhotos: { state: true },
    _activePlaylist: { state: true },
    _singlePhoto: { state: true },
    _lastFrame: { state: true },
    _syncing: { state: true },
  };

  constructor() {
    super();
    this._frames = [];
    this._advancingFrames = [];
    this._collectionSamples = new Map();
    this._galleries = [];
    this._libraryImages = [];
    this._playlists = [];
    this._pickerChanges = new Map();
    this._cropPointers = new Map();
  }

  set hass(hass) {
    const frame = this._frames.find(({ id }) => id === this._frameId);
    const watched = [frame?.battery_entity_id, frame?.idle_entity_id, this._following, this._collectionId];
    watched.push(...(frame?.collection_shortcuts ?? []));
    if (this._section === "collections" && this._collections) watched.push(...this._collections);
    if (watched.some(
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
    this._observer?.disconnect();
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
      this._error = requestError(error);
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
    this._collectionId = undefined;
    this._collectionSamples.clear();
    this._updatePlayback();
    this._galleries = [];
    this._playlists = [];
    this._libraryImages = [];
    this._photoSelection = undefined;
    this._playlist = undefined;
    this._gallery = undefined;
    this._managedGallery = undefined;
    this._previewImage = undefined;
    this._closeUpload();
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
    this._currentArtwork = player?.attributes.entity_picture;
    this._estimatedPhoto = player?.attributes.playback_estimated;
    const frame = this._frames.find((item) => item.id === this._frameId);
    this._following = player ? player.attributes.image_collection : frame?.image_collection;
    this._collectionError = player?.attributes.collection_error;
    this._activePlaylist = this._following ? undefined : player?.attributes.media_playlist;
    this._singlePhoto = Boolean(this._currentPhoto && player?.attributes.play_type === 0);
  }

  _openSection(section) {
    this._section = section;
  }

  _backFromSection() {
    if (this._busy) return;
    if (this._section === "delete-gallery") {
      this._error = "";
      this._section = "manage-galleries";
      return;
    }
    if (this._section === "collection" || this._section === "collections") {
      this._error = "";
      this._leaveCollection(this._collectionParent);
      return;
    }
    if (this._section === "ripples") {
      this._closeRipplePreview();
      this._section = undefined;
      this._error = "";
      this.updateComplete.then(() => this.renderRoot.querySelector(".library-actions .library-menu summary")?.focus());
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
      this._section = undefined;
      this._playlist = undefined;
      this._newGallery = undefined;
      this._error = "";
    }
  }

  async _loadGalleries() {
    this._galleries = await this._call("galleries");
    if (this._galleries.length < 2 || !this._galleries.some(({ name }) => name === this._gallery)) {
      this._gallery = undefined;
    }
  }

  _manageFolders(event) {
    event.currentTarget.closest("details").open = false;
    this._managedGallery = this._gallery ?? this._galleries[0]?.name;
    this._newGallery = this._managedGallery ? undefined : "";
    this._openSection("manage-galleries");
  }

  get _hasRipples() {
    return this._frames.find((frame) => frame.id === this._frameId)?.ripples;
  }

  get _galleryNameError() {
    const name = this._newGallery?.trim();
    if (!name) return "";
    if (name === "." || name === ".." || /[\/\\%?#\p{C}]/u.test(name)) return "Choose a valid folder name.";
    if (!this._allowsPlaylistSpaces && (!/^[A-Za-z0-9][A-Za-z0-9._-]*$/.test(name) || /[._-]$|__/.test(name))) {
      return "Use letters and numbers separated by a hyphen, underscore or dot on this frame.";
    }
    const key = name.toLowerCase();
    if (key === "ha_collection_cache") return "This name is reserved for image collections.";
    if (this._galleries.some((g) => g.name.toLowerCase() === key || g.label?.toLowerCase() === key)) {
      return "A folder with this name already exists.";
    }
    return "";
  }

  async _createGallery() {
    const name = this._newGallery.trim();
    await this._update("create_gallery", { name });
    await this._loadGalleries();
    if (!this._galleries.some((gallery) => gallery.name === name)) {
      throw new Error("Could not find the new folder. Check the folder list before trying again.");
    }
    this._newGallery = undefined;
    return name;
  }

  _saveGallery(event) {
    event.preventDefault();
    if (this._newGallery !== undefined) {
      this._run(async () => {
        this._managedGallery = await this._createGallery();
        this._notice = "Folder created.";
      }, event.submitter);
      return;
    }
    const label = new FormData(event.currentTarget).get("label").trim();
    if (!label) return;
    this._run(async () => {
      await this._update("rename_gallery", { name: this._managedGallery, label });
      await this._loadGalleries();
      this._notice = "Folder renamed.";
    }, event.submitter);
  }

  _deleteGallery(event) {
    const name = this._managedGallery;
    this._run(async () => {
      await this._update("delete_gallery", { name });
      this._section = "manage-galleries";
      await this._loadGalleries();
      this._managedGallery = this._galleries[0]?.name;
      if (!this._managedGallery) this._newGallery = "";
      await Promise.all([this._loadAllPhotos(), this._loadPlaylists()]);
      this._notice = "Folder deleted.";
    }, event.currentTarget);
  }

  async _chooseUpload(event) {
    const input = event.currentTarget;
    const file = input.files[0];
    if (!file) return;
    this._error = "";
    const dithered = input.id === "dithered-file";
    this._uploadDraft = {
      file, playlist: "", reading: true, framing: dithered ? "dithered" : "cover",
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
    if (!this._previewImage) this._error = "";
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
    const { file, framing, crop, playlist, newName, time } = this._uploadDraft;
    const data = new FormData();
    data.set("image", file);
    data.set("framing", framing);
    if (framing === "cover") data.set("crop", JSON.stringify([crop.x, crop.y, crop.zoom]));
    this._run(async () => {
      if (framing !== "dithered") data.set("gallery", "default");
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
      this._gallery = undefined;
      let error;
      try {
        if (newName !== undefined) {
          await this._update("save_playlist", {
            original_name: null,
            playlist: { name: newName, type: "duration", list: [{ name: image.path, duration: DEFAULT_DURATION }] },
          });
        } else if (playlist) {
          await this._addPhotoToPlaylist(playlist, image.path, time);
        }
        this._notice = playlist ? `Photo added to ${newName ?? playlist}.` : "Photo uploaded.";
      } catch (err) {
        error = `Photo uploaded. Could not add it to the playlist. ${requestError(err)}`;
      }
      await this._previewPhoto(image, this._libraryImages);
      dialog.close();
      if (error) this._error = error;
      if (!this._galleries.some(({ name }) => name === "default")) await this._loadGalleries();
      if (playlist && !error) await this._loadPlaylists();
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
    if (this._galleries.length < 2 || !this._galleries.some(({ name }) => name === this._pickerFilter)) this._pickerFilter = "";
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
      draggable: ".image",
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
    grid.children[target]?.querySelector(".playlist-tile")?.focus();
  }

  _removePlaylistPhotos() {
    if (!this._playlistRemoval?.size || !window.confirm("Remove the selected photos from this playlist?")) return;
    this._changeDraft({ items: this._draft.items.filter((_, i) => !this._playlistRemoval.has(i)) });
    this._playlistRemoval = undefined;
  }

  get _allowsPlaylistSpaces() {
    return this._frames.find(frame => frame.id === this._frameId)?.playlist_name_spaces;
  }

  get _playlistNameHasSpaces() {
    if (!this._draft || this._draft.name === this._draft.originalName) return false;
    const { name } = this._draft;
    return this._allowsPlaylistSpaces ? name.trim() !== name : /\s/u.test(name);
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
    const source = this._playlist.name;
    const base = (this._allowsPlaylistSpaces ? source : source.replaceAll(" ", "_")) + "-copy";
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
    this._previewPhotos = photos.filter((photo) => photo.path || photo.collection);
    await this._showPreviewAt(this._previewPhotos.indexOf(image));
  }

  async _showPreviewAt(index) {
    const image = this._previewPhotos?.[index];
    if (!image) return;
    this._playlistChoices = undefined;
    this._savingTo = undefined;
    this._previewIndex = index;
    this._error = "";
    this._previewImage = image;
    await this.updateComplete;
    this.renderRoot.querySelector(".photo-preview")?.showModal();
    this._syncDialogHistory();
    if (!image.thumbnail && !image.artworkOnly && this._previewImage === image) this._retryPreview(false);
    if (image.collection) {
      const photos = this._previewPhotos;
      this._loadCollectionPreview(photos[(index + 1) % photos.length]);
      this._loadCollectionPreview(photos[(index + photos.length - 1) % photos.length]);
    }
  }

  _beginDrag(event) {
    if (!event.isPrimary) return this._cancelDrag();
    if (event.button !== 0 || this._photoBusy || this._savingTo || this._playlistChoices ||
        this._previewPhotos.length < 2 || event.target.closest("button")) return;
    const stage = event.currentTarget;
    const track = stage.querySelector(".viewer-track");
    for (const animation of track.getAnimations()) animation.finish();
    this._drag = {
      id: event.pointerId, x: event.clientX, y: event.clientY,
      track, width: stage.clientWidth, offset: 0
    };
    stage.setPointerCapture(event.pointerId);
  }

  _dragPhoto(event) {
    const drag = this._drag;
    if (!drag || event.pointerId !== drag.id) return;
    const dx = event.clientX - drag.x;
    const dy = event.clientY - drag.y;
    if (!drag.offset) {
      if (Math.max(Math.abs(dx), Math.abs(dy)) < 5) return;
      if (Math.abs(dx) < Math.abs(dy) * 1.25) return this._cancelDrag();
    }
    drag.offset = Math.max(-drag.width, Math.min(dx, drag.width));
    drag.track.style.transform = `translate3d(${drag.offset}px,0,0)`;
  }

  _finishDrag(event) {
    if (this._drag?.id !== event.pointerId) return;
    this._dragPhoto(event);
    const drag = this._drag;
    if (!drag) return;
    const threshold = Math.min(80, drag.width * 0.2);
    const advance = Math.abs(drag.offset) >= threshold && !this._photoBusy && !this._playlistChoices;
    this._settleDrag(advance ? -Math.sign(drag.offset) : 0);
  }

  _cancelDrag() {
    if (this._drag) this._settleDrag(0);
  }

  _settleDrag(direction) {
    const {track, width, offset} = this._drag;
    this._drag = undefined;
    track.style.transform = "";
    if (direction) this._movePreview(direction);
    // The new photo becomes the center slide. Keep it under the finger until release.
    const remaining = offset + direction * width;
    if (remaining && !matchMedia("(prefers-reduced-motion: reduce)").matches) {
      track.animate([
        {transform:`translate3d(${remaining}px,0,0)`},
        {transform:"translate3d(0,0,0)"}
      ], {duration: 200, easing:"cubic-bezier(.2,.75,.25,1)"});
    }
  }

  _neighbor(direction) {
    const photos = this._previewPhotos;
    if (photos.length < 2 || this._playlistChoices || this._photoBusy) return nothing;
    const photo = photos[(this._previewIndex + direction + photos.length) % photos.length];
    return html`<div class="viewer-neighbor" aria-hidden="true" style=${"left:" + direction * 100 + "%"}>
      ${photo.thumbnail ? html`<img draggable="false" alt="" src=${photo.thumbnail}>` : nothing}
    </div>`;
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

  _addPhotoToPlaylist(name, path, time) {
    return this._update("add_photo_to_playlist", {
      name, path, ...(time ? { time: time.length === 5 ? time + ":00" : time } : {}),
    });
  }

  _addPreviewToPlaylist(event) {
    event.preventDefault();
    const name = this._playlistTarget;
    const time = event.currentTarget.elements.time?.value;
    this._run(async () => {
      const result = await this._addPhotoToPlaylist(name, this._previewImage.path, time);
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
        if (this._previewImage.collection) this._previewImage.path = null;
        dialog.close();
      } finally {
        this._deletingPreview = false;
      }
    });
  }

  _deleteSelectedPhotos(event) {
    const paths = this._selectedPhotos.map(({ path }) => path);
    const count = paths.length === 1 ? "1 photo" : `${paths.length} photos`;
    if (this._busy || !paths.length
      || !window.confirm(`Delete ${count} from the canvas? This affects every playlist that uses them.`)) return;
    this._run(async () => {
      const { deleted, failed } = await this._update("delete_images", { paths });
      const removed = new Set(deleted);
      this._libraryImages = this._libraryImages.filter(({ path }) => !removed.has(path));
      if (failed.length) {
        // Keep the remaining photos selected for another try.
        this._photoSelection = new Set(failed);
        throw new Error(`Deleted ${deleted.length} of ${paths.length} photos. The rest are still selected.`);
      }
      this._photoSelection = undefined;
      this._notice = deleted.length === 1 ? "1 photo deleted." : `${deleted.length} photos deleted.`;
    }, event.currentTarget);
  }

  get _selectedPhotos() {
    return this._filteredPhotos().filter(({ path }) => path && this._photoSelection?.has(path));
  }

  _selectPhoto(path, checked) {
    const selection = new Set(this._photoSelection);
    if (checked) selection.add(path);
    else selection.delete(path);
    this._photoSelection = selection;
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
    if (image.collection) return this._loadCollectionPreview(image);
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
      this._error = `Could not advance ${frame?.name ?? "the frame"}. ${requestError(error)}`;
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

  _renderAddMenu() {
    return html`
      <input id="library-file" type="file" accept="image/*,.heic,.heif" hidden @change=${this._chooseUpload}>
      <details class="overflow add-menu" @focusout=${this._closeMenuOnBlur} @keydown=${this._closeMenuOnEscape}>
        <summary class="button button-ghost button-icon" aria-label="Add" title="Add">
          <span class="plus" aria-hidden="true"></span>
        </summary>
        <div class="overflow-items">
          <button class="button button-ghost" ?disabled=${this._busy} @click=${(event) => {
            event.currentTarget.closest("details").open = false;
            const input = this.renderRoot.getElementById("library-file");
            input.value = "";
            input.click();
          }}>${this._sourceIcon("Photo")}Upload photo</button>
          <button class="button button-ghost" ?disabled=${this._busy} @click=${(event) => {
            event.currentTarget.closest("details").open = false;
            this._openSection("playlist");
            this._editPlaylist();
          }}>${this._sourceIcon("Playlist")}Create playlist</button>
          <button class="button button-ghost" ?disabled=${this._busy} @click=${(event) => {
            event.currentTarget.closest("details").open = false;
            this._browseCollection();
          }}>${this._sourceIcon("Image Collection")}Link image collection</button>
        </div>
      </details>`;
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

  _navigate(path) {
    const { customPanel, history, location } = this._navigationWindow;
    if (!this.isConnected || location.pathname !== this._navigationPath) return;
    if (!customPanel?.navigate) throw new Error("Home Assistant navigation is unavailable.");
    // Replace the temporary dialog entry so Back returns directly to the Library.
    return customPanel.navigate(path, { replace: Boolean(history.state?.[DIALOG_HISTORY_KEY]) });
  }

  _navigateLink(event) {
    if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    const link = event.currentTarget;
    this._run(() => this._navigate(link.getAttribute("href")), link);
  }

  _syncDialogHistory() {
    if (!this.isConnected || this._historyReturning) return;
    const { history, location } = this._navigationWindow;
    if (location.pathname !== this._navigationPath) return;
    const open = this._section === "ripples" || this.renderRoot.querySelector("dialog[open]");
    const marked = history.state?.[DIALOG_HISTORY_KEY];
    if (open && !marked) {
      // One history entry keeps Back inside the Library during frame management.
      history.pushState({ from: location.pathname, [DIALOG_HISTORY_KEY]: true }, "");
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
    const back = this._collectionParent || this._adding || this._playlistRemoval
      || (this._draft && this._playlist)
      || (this._section === "playlists" && (this._playlist || this._draft));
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
      ${this._busy && !this._busyButton && !this._deletingPreview
        ? html`<span class="spinner page-spinner" role="status" aria-label="Loading"></span>`
        : nothing}`;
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
          <p>Syncing folders, photo previews, and playlists…</p>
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
              ${this._renderAddMenu()}
              <details class="overflow library-menu" @focusout=${this._closeMenuOnBlur} @keydown=${this._closeMenuOnEscape}>
                <summary class="button button-icon" aria-label="Library actions" title="Library actions">
                  <span class="more-icon" aria-hidden="true"></span>
                </summary>
                <div class="overflow-items">
                  <button type="button" class="button button-ghost" ?disabled=${this._busy} @click=${(event) => {
                    event.currentTarget.closest("details").open = false;
                    this._openSection("battery");
                  }}>Battery optimizations…</button>
                  <button type="button" class="button button-ghost" ?disabled=${this._busy || !this._hasRipples} @click=${(event) => {
                    event.currentTarget.closest("details").open = false;
                    this._ripples = undefined;
                    this._openSection("ripples");
                    this.updateComplete.then(() => this.renderRoot.querySelector("#ripple-title")?.focus());
                    this._changeRipple("list");
                  }}>${this._hasRipples ? "Manage ripple effects…" : "Ripple effects not supported"}</button>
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
                  <button type="button" class="button button-ghost" ?disabled=${this._busy}
                    @click=${this._manageFolders}>Manage folders…</button>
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

  _collectionAction(operation, fields = {}) {
    return this._call("collections", { action: { operation, ...fields } });
  }

  _collectionName(id) {
    return this._hass.states?.[id]?.attributes.friendly_name || id;
  }

  _collectionCover(id) {
    const url = this._hass.states?.[id]?.attributes.entity_picture;
    return url ? html`<img src=${url} alt="">` : html`<div class="missing-cover">No preview</div>`;
  }

  _sourceIcon(type) {
    return html`
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor"
        stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        ${type === "Image Collection" ? svg`<path d="m12 3 10 5-10 5L2 8zM2 12l10 5 10-5M2 16l10 5 10-5"></path>`
          : type === "Playlist" ? svg`<path d="M3 5h17M3 11h9M3 17h7M16 11l6 4.5-6 4.5z"></path>`
          : svg`<rect x="3" y="3" width="18" height="18" rx="3"></rect>
            <circle cx="8.5" cy="8.5" r="1.5"></circle><path d="m21 15-5-5L5 21"></path>`}
      </svg>`;
  }

  _nowPlaying(photos) {
    const id = this._following;
    const playlist = this._activePlaylist;
    if (!id && !playlist && !this._singlePhoto) return nothing;

    // A photo sent by the app can have cached artwork but no editable Library entry.
    const photo = id ? undefined : this._libraryImages.find((image) => image.path === this._currentPhoto)
      ?? { path: this._currentPhoto, thumbnail: this._currentArtwork, artworkOnly: true };
    const status = id ? "Showing collection" : playlist ? "Showing playlist" : "Showing photo";
    const name = id ? this._collectionName(id) : playlist;
    const open = (event) => {
      if (id) return this._browseCollection(id);
      if (playlist) return this._openPlaylist(playlist, event.currentTarget);
      return this._previewPhoto(photo, photos.includes(photo) ? photos : [photo]);
    };
    return html`
      <button class="button now-playing" aria-haspopup="dialog" ?disabled=${this._busy}
        aria-label=${name ? `${status} ${name}` : status} @click=${open}>
        <span class="playing-name">
          ${id ? this._collectionCover(id) : this._thumbnail(photo)}
          <span>
            ${name ? html`<small>${status}</small>` : nothing}
            <strong>${name || status}</strong>
          </span>
        </span>
        <span class="library-chevron" aria-hidden="true"></span>
      </button>`;
  }

  get _pinnedCollections() {
    return this._frames.find((frame) => frame.id === this._frameId)?.collection_shortcuts ?? [];
  }

  _changeShortcut(event, add) {
    if (!add && !window.confirm("Remove this shortcut from Playlists? The image collection will stay in Home Assistant.")) return;
    const frame = this._frames.find((item) => item.id === this._frameId);
    this._run(async () => {
      const id = this._collectionId;
      frame.collection_shortcuts = await this._collectionAction(add ? "pin" : "unpin", { entity_id: id });
      if (add) this._collectionSamples.set(id, this._collectionPhotos.slice(0, 7));
      else this._collectionSamples.delete(id);
      this._leaveCollection();
      this._notice = add ? "Linked to playlists." : "Shortcut removed.";
    }, event.currentTarget);
  }

  _leaveCollection(parent) {
    this._observer?.disconnect();
    this._collectionPhotos = [];
    if (parent !== "collections") this._collections = undefined;
    this._collectionId = undefined;
    this._section = parent;
    this._collectionParent = undefined;
  }

  _browseCollection(id) {
    this._collectionId = id;
    this._collectionPhotos = [];
    this._collectionParent = this._section;
    this._section = id ? "collection" : "collections";
    this._run(async () => {
      if (!id) {
        this._collections = await this._collectionAction("list");
        return;
      }
      const photos = await this._collectionAction("browse", { entity_id: id });
      this._collectionPhotos = photos.map((photo) => ({ ...photo, collection: id }));
      if (this._pinnedCollections.includes(id)) this._collectionSamples.set(id, this._collectionPhotos.slice(0, 7));
      await this.updateComplete;
      this._observer = new IntersectionObserver((entries, observer) => {
        for (const { target, isIntersecting } of entries) {
          if (!isIntersecting || !target.isConnected) continue;
          observer.unobserve(target);
          this._loadCollectionPreview(this._collectionPhotos[Number(target.dataset.index)]);
        }
      }, { rootMargin: "180px" });
      this.renderRoot.querySelectorAll(".collection-grid button").forEach((el) => this._observer.observe(el));
    });
  }

  async _loadCollectionPreview(photo) {
    if (!photo || photo.loading || photo.thumbnail) return;
    photo.loading = true;
    try {
      const data = await this._collectionAction("preview", { entity_id: photo.collection, item: photo.id });
      photo.thumbnail = "data:image/jpeg;base64," + data;
    } catch {
      photo.thumbnail = null;
    } finally {
      photo.loading = false;
      this.requestUpdate();
    }
  }

  _controlCollection(event, operation, item) {
    const button = event.currentTarget;
    const dialog = button.closest(".photo-preview");
    this._run(async () => {
      const follow = operation === "follow";
      await this._collectionAction(operation, follow ? { entity_id: this._collectionId, item } : {});
      if (follow || operation === "stop") {
        dialog?.close();
        this._following = follow ? this._collectionId : undefined;
        const frame = this._frames.find((item) => item.id === this._frameId);
        frame.image_collection = this._following;
        this._leaveCollection();
      }
    }, button);
  }

  _saveCollectionPhoto(event) {
    const photo = this._previewImage;
    if (this._galleries.length > 1 && !this._savingTo) {
      this._savingTo = this._galleries[0].name;
      return;
    }
    this._run(async () => {
      photo.path = await this._collectionAction("save", {
        entity_id: photo.collection, item: photo.id, gallery: this._savingTo || this._galleries[0].name,
      });
      this._savingTo = undefined;
      this._notice = "Photo saved to Library.";
      await this._loadAllPhotos();
    }, event.currentTarget);
  }

  _openCollectionInMediaBrowser(event) {
    this._run(async () => {
      const { config_entry_id: entryId } = await this._hass.callWS({
        type: "config/entity_registry/get", entity_id: this._collectionId,
      });
      if (!entryId) throw new Error("Could not find this image collection in Home Assistant.");
      // The media browser encodes each folder as a media type and ID.
      const root = "media-source://collection_image";
      const folders = [`app,${root}`, `,${root}/${entryId}`].map(encodeURIComponent);
      await this._navigate(`/media-browser/browser/${folders.join("/")}`);
    }, event.currentTarget);
  }

  _collectionPages() {
    const id = this._collectionId;
    const listing = !id;
    const active = id && id === this._following;
    const pinned = this._pinnedCollections.includes(id);
    const current = this._hass.states?.[id]?.attributes.current_media_id;
    return html`<div class="collection-page">
      <div class="collection-top">
        ${this._dialogNavButton()}
        <h2 id="library-dialog-title" tabindex="-1">${listing ? "Link image collection" : this._collectionName(id)}</h2>
        ${listing ? nothing : html`
          <details class="overflow collection-menu" @focusout=${this._closeMenuOnBlur} @keydown=${this._closeMenuOnEscape}>
            <summary class="button button-icon button-ghost" aria-label="Collection actions">
              <span class="more-icon" aria-hidden="true"></span>
            </summary>
            <div class="overflow-items">
              <button class="button button-ghost" ?disabled=${this._busy}
                @click=${this._openCollectionInMediaBrowser}>Open in media browser</button>
              ${pinned ? html`
                <button class="button button-ghost" ?disabled=${this._busy}
                  @click=${(event) => this._changeShortcut(event, false)}>Remove from playlists…</button>` : nothing}
            </div>
          </details>`}
      </div>
      ${listing ? html`
        <div class="collection-scroll">
          ${this._collections ? html`<div class="books">
            ${this._collections.map((entity) => html`<button class="book" ?disabled=${this._busy}
              @click=${() => this._browseCollection(entity)}>
              ${this._collectionCover(entity)}
              <span>${this._collectionName(entity)}${this._following === entity ? html`<i aria-label="Following"></i>` : nothing}
                ${this._pinnedCollections.includes(entity) ? html`<small class="added-mark">Linked</small>`
                  : html`<span class="library-chevron"></span>`}</span>
            </button>`)}
            <a class="button add-photos-tile create-collection"
              href="/config/helpers/add?domain=collection_image" @click=${this._navigateLink}>
              <span class="plus" aria-hidden="true"></span>
              Create image collection
              <small>in Home Assistant</small>
            </a>
          </div>` : nothing}
        </div>
      ` : html`
        <div class="collection-scroll" id="photos">
          <div class="collection-grid">
            ${this._collectionPhotos.map((photo, index) => html`
              <button aria-label=${"Photo " + (index + 1)} data-index=${index}
                class="button button-media thumbnail" @click=${() => this._previewPhoto(photo, this._collectionPhotos)}>
                ${photo.thumbnail ? html`<img src=${photo.thumbnail} alt="">`
                  : photo.thumbnail === null ? "No preview" : html`<span class="spinner"></span>`}
                ${photo.id === current ? this._photoStatus("Current photo") : nothing}
              </button>`)}
          </div>
          ${!this._collectionPhotos.length && !this._busy && !this._error ? html`<p class="empty">No photos available.</p>` : nothing}
        </div>
        <div class="collection-foot">
          ${!pinned && this._collectionParent === "collections" ? html`
            <span>Link to ${this._frames.find((frame) => frame.id === this._frameId)?.name}.</span>
            <button class="button button-primary" ?disabled=${this._busy}
              @click=${(event) => this._changeShortcut(event, true)}>Link to playlists</button>
          ` : active ? html`<span class="playlist-active">Following</span>
            <div class="collection-controls">
              ${["previous", "next"].map((action) => {
                const label = action === "previous" ? "Previous photo" : "Next photo";
                return html`<button class="button button-icon" aria-label=${label} title=${label}
                  ?disabled=${this._busy || !current} @click=${(event) => this._controlCollection(event, action)}>
                  <span class=${action === "previous" ? "next-icon previous-icon" : "next-icon"}></span>
                </button>`;
              })}
            </div>
            <button class="button" ?disabled=${this._busy}
              @click=${(event) => this._controlCollection(event, "stop")}>Stop following</button>` :
          html`<span>Show the current photo and follow changes.</span>
            <button class="button button-primary" ?disabled=${this._busy || !current}
              @click=${(event) => this._controlCollection(event, "follow")}><span class="play-icon" aria-hidden="true"></span>Play</button>`}
        </div>
      `}
    </div>`;
  }

  _renderSection() {
    if (this._section === "collection" || this._section === "collections") return this._collectionPages();
    if (this._section === "battery") return this._renderBatteryOptions();
    if (this._section === "manage-galleries" || this._section === "delete-gallery") return this._renderGalleryManager();
    if (this._adding) return this._renderPicker();
    if (this._draft) return this._renderEditor();
    return this._playlist ? this._renderPlaylist() : this._renderPlaylists();
  }

  _filteredPhotos(folder = this._gallery) {
    return folder
      ? this._libraryImages.filter(({ path }) => path.startsWith(`/gallerys/${folder}/`))
      : this._libraryImages;
  }

  _playlistEntries() {
    const collections = this._pinnedCollections.map((collection) => {
      const thumbnail = this._hass.states?.[collection]?.attributes.entity_picture;
      // Reuse previews from the collection viewer. Listing shortcuts must not fetch whole collections.
      const samples = this._collectionSamples.get(collection)?.map((photo) => photo.thumbnail).filter(Boolean);
      return {
        collection, name: this._collectionName(collection), thumbnail,
        thumbnails: samples?.length ? samples : thumbnail ? [thumbnail] : [],
      };
    });
    return [...collections, ...this._playlists];
  }

  _entryLabel(playlist) {
    const type = playlist.collection ? "Image Collection" : "Playlist";
    return `${type} ${playlist.name}${this._isPlaying(playlist) ? ", active" : ""}`;
  }

  _openPlaylistEntry(playlist, button) {
    if (playlist.collection) this._browseCollection(playlist.collection);
    else this._openPlaylist(playlist.name, button);
  }

  _renderLibrary() {
    const photos = this._filteredPhotos();
    const shortcuts = this._playlistEntries();
    const viewAll = () => this._openSection("playlists");
    const selectable = photos.filter(({ path }) => path);
    const selecting = Boolean(this._photoSelection && selectable.length);
    const selected = selecting ? this._selectedPhotos : [];
    const allSelected = selected.length === selectable.length;
    return html`
      ${this._canShortenIdle || this._shortPlaylists.length ? html`
        <div class="battery-banner">
          <span>Battery optimizations available</span>
          <button type="button" class="button" ?disabled=${this._busy} @click=${() => this._openSection("battery")}>Review</button>
        </div>` : nothing}
      ${this._following && this._collectionError ? html`<p class="message error">Could not display the latest collection photo.</p>` : nothing}
      <div class="library-layout">
        ${this._nowPlaying(photos)}
        <div class="library-playlists">
          <h3>
            <span>Playlists</span>
            <button class="playlist-heading-link" aria-label="View all playlists" aria-haspopup="dialog"
              ?disabled=${this._busy} @click=${viewAll}>
              Playlists<span class="library-chevron" aria-hidden="true"></span>
            </button>
          </h3>
          ${shortcuts.length ? html`
            <div class="playlist-covers">
              ${shortcuts.map((playlist) => html`
                <button type="button" class="button button-media playlist-cover" ?disabled=${this._busy}
                  aria-label=${this._entryLabel(playlist)}
                  @click=${(event) => this._openPlaylistEntry(playlist, event.currentTarget)}>
                  <span class="thumbnail">${this._thumbnail(playlist)}</span>
                  <span class="playlist-label">${playlist.name}</span>
                </button>`)}
            </div>` : this._busy ? nothing : html`<p class="empty">No playlists on this frame.</p>`}
          <button class="button button-ghost all-playlists" aria-label="View all playlists" aria-haspopup="dialog"
            ?disabled=${this._busy} @click=${viewAll}>
            View all<span class="library-chevron" aria-hidden="true"></span>
          </button>
        </div>
        <div class="library-photos">
          <div class="library-section-header">
            <h3>${selecting ? `${selected.length} selected` : "Photos"}</h3>
            <div class="actions">
              ${selecting ? html`
                <button type="button" class="button" ?disabled=${this._busy}
                  @click=${() => { this._error = ""; this._photoSelection = undefined; }}>Cancel</button>
                <button type="button" class="button" ?disabled=${this._busy} @click=${() => {
                  this._photoSelection = new Set(allSelected ? [] : selectable.map(({ path }) => path));
                }}>${allSelected ? "Select none" : "Select all"}</button>
                <button type="button" class="button button-destructive" ?disabled=${this._busy || !selected.length}
                  @click=${this._deleteSelectedPhotos}>Delete</button>` : html`
                ${this._galleries.length > 1 ? html`
                  <div class="gallery-filter">
                    <select aria-label="Folder filter" ?disabled=${this._busy}
                      @change=${(event) => { this._gallery = event.target.value || undefined; }}>
                      <option value="" .selected=${!this._gallery}>All folders</option>
                      ${this._galleries.map(({ name, label = name }) => html`
                        <option value=${name} .selected=${name === this._gallery}>${label}</option>`)}
                    </select>
                    <span class="dropdown-chevron" aria-hidden="true"></span>
                  </div>` : nothing}
                ${selectable.length ? html`
                  <button type="button" class="button" ?disabled=${this._busy}
                    @click=${() => { this._photoSelection = new Set(); }}>Select</button>` : nothing}`}
            </div>
          </div>
          ${this._busy && !this._libraryImages.length ? nothing : this._renderImages(photos, selecting ? "select" : "gallery")}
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
            ${this._dialogNavButton()}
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
                const author = builtin || name === "Logo_Ripple" ? "BLOOMIN8" : preset ? catalog.authors[name] : undefined;
                const title = preset ? preset.replaceAll("_", " ") : name ?? "Off";
                const key = `installed:${name}`;
                return html`<div class="ripple-item">
                  <div class="ripple-row">
                    <label>
                      <input type="radio" name="ripple" .checked=${this._rippleChoice === name} ?disabled=${this._busy}
                        @change=${() => { this._rippleChoice = name; }}>
                      <span class="ripple-caption">${title}
                        ${author ? html`<small>by ${author}</small>` : nothing}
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
              <div class="ripple-list">
                ${Object.entries(catalog.names).map(([id, title]) => {
                  const installed = options.some(({ name }) => name === id);
                  const label = title.replaceAll("_", " ");
                  const key = `catalog:${id}`;
                  return html`<div class="ripple-item">
                    <div class="ripple-row">
                      <span class="ripple-caption">${label}<small>by ${catalog.authors[id]}</small></span>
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

  _batteryResult(passed, title, detail, action = nothing) {
    return html`
      <div class="battery-result">
        <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor"
          stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"
          role="img" aria-label=${passed == null ? "Unknown" : passed ? "Optimized" : "Needs attention"}
          class=${passed == null ? "" : passed ? "battery-check" : "battery-cross"}>
          <path d=${passed == null ? "M6 12h12" : passed ? "M4 12l5 5L20 6" : "M6 6l12 12M18 6L6 18"}></path>
        </svg>
        <div><h3>${title}</h3><p>${detail}</p></div>
        ${action}
      </div>`;
  }

  _renderBatteryOptions() {
    const idle = this._idleSelect;
    const active = this._playlists.find(({ name }) => name === this._activePlaylist);
    const longInterval = Number.isFinite(active?.shortest_duration) && active.shortest_duration >= SECONDS_PER_HOUR;
    const short = this._shortPlaylists;
    const canShorten = this._canShortenIdle;
    const idleAvailable = canShorten || idle?.state === "10 seconds";
    return html`
      <section class="battery-options">
        ${this._dialogHeading("Battery optimizations")}
        ${this._batteryResult(idleAvailable ? !canShorten : null, "Idle timeout",
          idleAvailable ? idle.state : "Unavailable",
          canShorten ? html`
            <button type="button" class="button" ?disabled=${this._busy} @click=${(event) => this._run(async () => {
              await this._hass.callService("select", "select_option", { option: "10 seconds" }, { entity_id: idle.entity_id });
              this._notice = "Idle timeout updated.";
            }, event.currentTarget)}>Set to 10 seconds</button>` : nothing)}
        ${this._singlePhoto ? this._batteryResult(true, "Single photo", "No scheduled playlist changes") : nothing}
        ${longInterval ? this._batteryResult(true, "Current playlist", "At least 1 hour per photo") : nothing}
        ${short.map(({ name }) => this._batteryResult(false, name === this._activePlaylist ? "Current playlist" : name,
          "Some photos change in under 1 hour", html`
            <button type="button" class="button" ?disabled=${this._busy} @click=${(event) => this._run(async () => {
              this._playlist = await this._call("playlists", { name });
              this._section = "playlist";
              this._editPlaylist(this._playlist, name);
            }, event.currentTarget)}>Edit</button>`))}
        ${!short.length && !this._singlePhoto && !longInterval
          ? this._batteryResult(null, "Saved playlists", "No short intervals found") : nothing}
      </section>`;
  }

  _renderGalleryManager() {
    const gallery = this._galleries.find(({ name }) => name === this._managedGallery);
    const photos = gallery ? this._filteredPhotos(gallery.name) : [];
    const count = photos.length === 1 ? "1 photo" : `${photos.length} photos`;
    const previews = photos.filter((photo) => photo.thumbnail).slice(0, 5);
    const thumbnails = previews.length ? html`
      <div class="folder-thumbnails">
        ${previews.map((photo) => html`<span class="thumbnail">${this._thumbnail(photo)}</span>`)}
      </div>` : nothing;
    if (this._section === "delete-gallery" && gallery) {
      return html`
        <section class="folder-confirm">
          <h2 id="library-dialog-title" tabindex="-1">Delete “${gallery.label ?? gallery.name}”?</h2>
          <p>${photos.length
            ? html`This will permanently delete the folder and its <strong>${count}</strong> from the frame.`
            : "This will permanently delete the empty folder from the frame."}</p>
          ${thumbnails}
          <div class="actions">
            <button type="button" class="button" ?disabled=${this._busy} @click=${this._backFromSection}>Cancel</button>
            <button type="button" class="button button-destructive" ?disabled=${this._busy}
              @click=${this._deleteGallery}>Delete folder</button>
          </div>
        </section>`;
    }
    const error = this._galleryNameError;
    return html`
      <section>
        ${this._dialogHeading("Manage folders")}
        <form class="manage-gallery-form" @submit=${this._saveGallery}>
          ${this._newGallery !== undefined ? html`
            <div class="form-field">
              <label for="new-gallery">New folder name</label>
              <div class="name-controls">
                <input id="new-gallery" required .value=${this._newGallery} ?disabled=${this._busy}
                  aria-invalid=${Boolean(error)} aria-describedby=${error ? "gallery-error" : nothing}
                  @input=${(event) => { this._newGallery = event.target.value; }}>
                ${gallery ? html`<button class="button button-icon" type="button" ?disabled=${this._busy}
                  aria-label="Cancel new folder" @click=${() => { this._newGallery = undefined; this._error = ""; }}>×</button>` : nothing}
              </div>
              ${error ? html`<small class="message error" id="gallery-error" role="alert">${error}</small>` : nothing}
            </div>
            <div class="actions">
              <button type="submit" class="button button-primary"
                ?disabled=${this._busy || !this._newGallery.trim() || error}>Create folder</button>
            </div>` : gallery ? html`
            <label class="form-field">
              <span class="folder-label">Folder <span class="folder-note" aria-live="polite">${count}</span></span>
              <select id="gallery-select" ?disabled=${this._busy} @change=${async (event) => {
                this._error = "";
                const name = event.target.value;
                if (name !== CREATE_NEW) {
                  this._managedGallery = name;
                  return;
                }
                this._newGallery = "";
                await this.updateComplete;
                this.renderRoot.getElementById("new-gallery")?.focus();
              }}>
                ${this._galleries.map(({ name, label = name }) => html`
                  <option value=${name} .selected=${name === gallery.name}>${label}</option>`)}
                <option value=${CREATE_NEW}>+ Create folder…</option>
              </select>
            </label>
            ${thumbnails}
            <label class="form-field">Name in Home Assistant
              <input name="label" .value=${gallery.label ?? gallery.name} required ?disabled=${this._busy}>
            </label>
            <div class="actions">
              <button type="button" class="button button-destructive" ?disabled=${this._busy}
                @click=${() => { this._error = ""; this._section = "delete-gallery"; }}>Delete folder…</button>
              <button type="submit" class="button button-primary" ?disabled=${this._busy}>Rename</button>
            </div>` : nothing}
        </form>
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
            this._openSection("playlist");
            this._editPlaylist({ list: [{ ...photo, name: photo.path }] });
            this._dirty = true;
          }}>Create playlist</button>` : nothing}
        </div>
      </form>`;
  }

  _movePreview(direction) {
    const count = this._previewPhotos?.length;
    if (this._photoBusy || this._savingTo || this._playlistChoices || !(count > 1)) return;
    this._showPreviewAt((this._previewIndex + direction + count) % count);
  }

  _previewKeys(event) {
    if (event.altKey || event.metaKey || event.ctrlKey || this._playlistChoices) return;
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    this._movePreview(event.key === "ArrowLeft" ? -1 : 1);
  }

  _previewArrow(direction) {
    const previous = direction === -1;
    return html`<button type="button" class="button button-icon viewer-arrow"
      aria-label=${previous ? 'Previous picture' : 'Next picture'} @click=${()=>this._movePreview(direction)}>
      <svg width="21" height="21" viewBox="0 0 24 24" fill="none" stroke="currentColor"
        stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <path d=${previous ? 'M15 6l-6 6 6 6' : 'M9 6l6 6-6 6'}></path>
      </svg>
    </button>`;
  }

  _renderPhotoPreview() {
    const preview = this._previewImage;
    return html`
      <dialog class="photo-dialog photo-preview" aria-label="Photo preview" @keydown=${this._previewKeys}
        @close=${() => {
          this._photoBackdropStart = false;
          this._drag = undefined;
          this._savingTo = undefined;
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
            ${this._playlistChoices || this._savingTo || preview.artworkOnly ? nothing : preview.collection && !preview.path ? html`
              <button class="button save-to-library" title="Save to Library" aria-label="Save to Library"
                ?disabled=${this._busy || !this._galleries.length} @click=${this._saveCollectionPhoto}>
                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor"
                  stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <path d="M19 21l-7-5-7 5V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2zM9 9h6m-3-3v6"></path>
                </svg>
                <span>Save to Library</span>
              </button>` : html`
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
          <div class="viewer-stage">
            <div class="viewer-viewport"
              @pointerdown=${this._beginDrag} @pointermove=${this._dragPhoto}
              @pointerup=${this._finishDrag} @pointercancel=${this._cancelDrag}
              @lostpointercapture=${this._cancelDrag}>
              <div class="viewer-track">
                ${this._neighbor(-1)}
                <img draggable="false" src=${preview.thumbnail} alt="Selected photo" @error=${() => {
                  if (this._previewImage !== preview) return;
                  if (preview.collection || preview.artworkOnly) {
                    preview.thumbnail = null;
                    this.requestUpdate();
                    return;
                  }
                  if (preview.retried) this._previewImage = { ...preview, thumbnail: null };
                  else this._retryPreview(false);
                }}>
                ${this._neighbor(1)}
              </div>
            </div>
            ${this._previewPhotos.length > 1 && !this._photoBusy && !this._playlistChoices && !this._savingTo
              ? html`${this._previewArrow(-1)}${this._previewArrow(1)}` : nothing}
          </div>
        ` : preview.loading && !preview.manualRetry ? html`<p class="empty" role="status">Fetching photo…</p>` : html`
          <p class="empty">${preview.loading ? "Fetching photo…" : "Preview unavailable."}</p>
          ${this._deletingPreview || preview.artworkOnly ? nothing : html`
            <button type="button" class="button" ?disabled=${this._busy || preview.loading} aria-busy=${Boolean(preview.loading)}
              @click=${() => this._retryPreview(true)}>Retry preview</button>`}`}
        ${this._error ? html`<p class="message error" role="alert">${this._error}</p>` : nothing}
        ${this._deletingPreview ? html`
          <div class="photo-delete-progress" role="status">
            <span class="spinner button-spinner" aria-hidden="true"></span>Deleting…
          </div>` : this._playlistChoices ? this._renderPhotoPlaylistPicker() : this._savingTo ? html`
          <div class="photo-preview-actions">
            <select aria-label="Folder" ?disabled=${this._busy} @change=${(event) => { this._savingTo = event.target.value; }}>
              ${this._galleries.map(({ name, label }) => html`<option value=${name}>${label}</option>`)}
            </select>
            <button class="button" ?disabled=${this._busy} @click=${() => { this._savingTo = undefined; }}>Cancel</button>
            <button class="button button-primary" ?disabled=${this._busy} @click=${this._saveCollectionPhoto}>Save</button>
          </div>` : preview.collection ? html`
          <div class="photo-preview-actions">
            <span>Changes the photo for everyone following this collection.</span>
            <button class="button button-primary" ?disabled=${this._busy}
              @click=${(event) => this._controlCollection(event, "follow", preview.id)}>Play from here</button>
          </div>` : this._previewPlaylist ? html`
          <div class="photo-preview-actions">
            <button type="button" class="button button-destructive remove-from-playlist" ?disabled=${this._busy}
              @click=${this._removePreviewFromPlaylist}>Remove photo from playlist</button>
            <button type="button" class="button button-primary" ?disabled=${this._playbackBusy || preview.loading}
              @click=${(event) => this._sendPhoto(event, this._previewPlaylist)}>Play from this photo</button>
          </div>` : nothing}
        ${this._renderNotice()}
      </dialog>`;
  }

  _uploadPlaylistError(name) {
    if (!name) return "";
    if (!name.trim() || name.trim() !== name) return "Enter a name without leading or trailing spaces.";
    if (!this._allowsPlaylistSpaces && /\s/u.test(name)) return "This frame does not support spaces in playlist names.";
    if (name === "." || name === ".." || /[\/\\%?#\p{C}]/u.test(name)) return "Choose a valid playlist name.";
    if (this._playlists.some((item) => item.name.toLowerCase() === name.toLowerCase())) {
      return "A playlist already uses that name.";
    }
    return "";
  }

  _renderUpload() {
    const draft = this._uploadDraft;
    const dithered = draft.framing === "dithered";
    const screen = this._frames.find(({ id }) => id === this._frameId).screen ?? {
      width: 1200, height: 1600, orientation: "portrait", fill_mode: "auto", contain_color: "white",
    };
    const landscape = screen.orientation === "landscape";
    const ratio = landscape ? screen.height / screen.width : screen.width / screen.height;
    const creating = draft.newName !== undefined;
    const nameError = this._uploadPlaylistError(draft.newName);
    const scheduled = this._playlists.some(({ name, type }) => name === draft.playlist && type === "time");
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
        <h2 id="upload-title">${dithered ? "Show pre-dithered file" : "Upload photo"}</h2>
        ${dithered ? html`<p class="message">A pre-dithered file contains pixels already converted to your frame’s colors and resolution. The canvas displays it immediately and stores it separately from your folders.</p>
          <p><a href="https://bloomin8.readme.io/reference/post_image-dataupload" target="_blank" rel="noopener noreferrer">BLOOMIN8 file format reference</a></p>
          <input type="file" id="dithered-file" accept=".bin,.dat,.raw,.imgdata,application/octet-stream" hidden @change=${this._chooseUpload}>
          ${draft.file ? html`<p class="message">${draft.file.name}</p>` : nothing}` : html`
          ${creating ? html`
            <div class="form-field">
              <label for="upload-playlist-name">New playlist name</label>
              <div class="name-controls">
                <input id="upload-playlist-name" required .value=${draft.newName} ?disabled=${this._busy}
                  aria-invalid=${Boolean(nameError)} aria-describedby=${nameError ? "playlist-error" : nothing}
                  @input=${(event) => { this._uploadDraft = { ...draft, newName: event.target.value }; }}>
                <button class="button button-icon" type="button" aria-label="Cancel new playlist" ?disabled=${this._busy}
                  @click=${() => { this._uploadDraft = { ...draft, playlist: "", newName: undefined }; }}>×</button>
              </div>
              ${nameError ? html`<small class="message error" id="playlist-error" role="alert">${nameError}</small>` : nothing}
            </div>` : html`
            <label class="upload-field">Add to playlist
              <select id="upload-playlist" ?disabled=${this._busy} @change=${async (event) => {
                const playlist = event.target.value;
                this._uploadDraft = { ...draft, playlist, time: "", newName: playlist === CREATE_NEW ? "" : undefined };
                if (playlist === CREATE_NEW) {
                  await this.updateComplete;
                  this.renderRoot.getElementById("upload-playlist-name")?.focus();
                }
              }}>
                <option value="" .selected=${!draft.playlist}>No playlist</option>
                ${this._playlists.filter((item) => item.type && !item.unreadable).map(({ name }) => html`
                  <option value=${name} .selected=${name === draft.playlist}>${name}</option>`)}
                <option value=${CREATE_NEW}>+ Create playlist…</option>
              </select>
            </label>`}
          ${scheduled ? html`<label class="form-field">Time to show photo
            <input type="time" required .value=${draft.time} ?disabled=${this._busy}
              @input=${(event) => { this._uploadDraft = { ...draft, time: event.target.value }; }}>
          </label>` : nothing}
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
          ` : html`<button type="button" class="button button-primary" ?disabled=${this._busy || !draft.ready
              || (creating && (!draft.newName || nameError)) || (scheduled && !draft.time)}
            @click=${this._upload}>${dithered ? "Show on canvas" : creating ? "Create and upload" : "Upload photo"}</button>`}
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
          ` : this._galleries.length > 1 ? html`
            <select aria-label="Filter by folder" ?disabled=${this._busy}
              @change=${(e) => { this._pickerFilter = e.target.value; }}>
              <option value="" .selected=${!this._pickerFilter}>All folders</option>
              ${this._galleries.map(({ name, label = name }) => html`
                <option value=${name} .selected=${name === this._pickerFilter}>${label}</option>`)}
            </select>` : nothing}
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
          const current = image.path && image.path === this._currentPhoto;
          const status = this._estimatedPhoto ? "Active photo" : "Now showing";
          return html`
            <article class=${mode === "select" && this._photoSelection.has(image.path) ? "image selected" : "image"}>
              ${current ? this._photoStatus(status) : nothing}
              ${picked ? html`
                <label class="thumbnail selectable photo-choice">
                  ${this._thumbnail(image)}
                  <input type="checkbox" aria-label=${`Select photo ${index + 1}`}
                    .checked=${picked.has(image.path) || this._pickerChanges.has(image.path)}
                    ?disabled=${this._busy || picked.has(image.path)}
                    @change=${(e) => this._pickPhoto(image, e.target.checked)}>
                </label>` : mode === "select" && image.path ? html`
                <label class="thumbnail selectable photo-choice">
                  ${this._thumbnail(image)}
                  <input type="checkbox" aria-label=${`Select photo ${index + 1}`}
                    .checked=${this._photoSelection.has(image.path)} ?disabled=${this._busy}
                    @change=${(event) => this._selectPhoto(image.path, event.target.checked)}>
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

  _isPlaying({ collection, name }) {
    return collection ? collection === this._following : name === this._activePlaylist;
  }

  _renderPlaylists() {
    const entries = this._playlistEntries();
    return html`
      <section>
        <div class="section-header">
          ${this._dialogHeading("Playlists")}
          <button type="button" class="button button-primary" ?disabled=${this._busy} @click=${() => this._editPlaylist()}>Create playlist</button>
        </div>
        ${entries.length ? html`
          <div class="collections">
            ${entries.map((playlist) => html`
              <button type="button" class="button playlist-row" ?disabled=${this._busy}
                aria-label=${this._entryLabel(playlist)}
                @click=${(event) => this._openPlaylistEntry(playlist, event.currentTarget)}>
                <span class="playlist-row-content">
                  <span class="playlist-row-name">
                    <span>${playlist.name}</span>
                    ${this._isPlaying(playlist) ? html`<span class="playback-badge">Active</span>` : nothing}
                  </span>
                  ${playlist.thumbnails?.length ? html`<span class="playlist-samples">
                    ${playlist.thumbnails.map((url) => html`<img src=${url} alt="" loading="lazy">`)}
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
          <small class="error" id="name-spaces">${this._allowsPlaylistSpaces
            ? "Remove spaces at the start or end of the name."
            : "Playlist names cannot contain spaces. Use a hyphen or underscore."}</small>` : nothing}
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
              ${draft.items.length ? html`
                <button type="button" class="button button-ghost" ?disabled=${this._busy}
                  @click=${() => { this._playlistRemoval = new Set(); }}>Remove photos</button>` : nothing}
              <button type="submit" class="button button-primary" form="playlist-editor" ?disabled=${this._busy || !draft.name.trim() || this._playlistNameHasSpaces}>Save</button>`}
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
            <ol class="image-grid playlist-grid ${draft.type === "time" ? "schedule-list" : ""} ${sortable ? "playlist-sortable" : ""}" aria-label="Playlist photos">
              ${repeat(draft.items, item => item, (item, index) => this._renderPlaylistTile(item, index))}
              ${removal ? nothing : html`
                <li role="none">
                  <button type="button" class="button add-photos-tile" @click=${this._addImages}>
                    <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor"
                      stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                      <path d="M12 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7M4 20l9-9 8 8M19 2v6m-3-3h6"></path>
                      <circle cx="8.5" cy="8.5" r="1.5"></circle>
                    </svg>
                    Add photos
                  </button>
                </li>`}
            </ol>
            ${sortable ? html`<p class="playlist-reorder-hint">Hold and drag a photo to reorder.</p>` : nothing}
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
