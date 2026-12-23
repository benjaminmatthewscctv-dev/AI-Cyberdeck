// Brightness for a screen with no backlight control Linux can reach (the VENTUNO Q's HDMI port). It darkens the picture
// with a black layer over everything, which touches pass through; the backlight itself does not change.
// The level is kept in ~/.config/deck-brightness.json {"level": 20..100}. The Dispatcher (brightness.py) writes the same
// file, so the slider here and the one on its page follow each other.
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import GObject from 'gi://GObject';
import Meta from 'gi://Meta';
import St from 'gi://St';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {QuickSlider, SystemIndicator} from 'resource:///org/gnome/shell/ui/quickSettings.js';

const LOW = 20;          // never darker: the slider must stay readable to turn it back up. brightness.py has the same limit
const SAVE_MS = 300;     // while a finger is on the slider, write the file at most this often

const FILE = GLib.build_filenamev([GLib.get_user_config_dir(), 'deck-brightness.json']);
const RUNNING = GLib.build_filenamev([GLib.get_user_runtime_dir(), 'deck-brightness.pid']);

const Slider = GObject.registerClass(class DeckBrightnessSlider extends QuickSlider {
    _init(onMove) {
        super._init({iconName: 'display-brightness-symbolic'});
        this.slider.accessible_name = 'Screen brightness';
        this._moved = this.slider.connect('notify::value', () => onMove(this.slider.value));
    }

    show_level(level) {
        this.slider.block_signal_handler(this._moved);
        this.slider.value = (level - LOW) / (100 - LOW);
        this.slider.unblock_signal_handler(this._moved);
    }
});

export default class DeckBrightness extends Extension {
    enable() {
        this._level = 100;
        this._timer = 0;

        this._shade = new St.Widget({name: 'deckBrightnessShade', reactive: false, visible: false, style: 'background-color: #000;'});
        this._shade.add_constraint(new Clutter.BindConstraint({source: global.stage, coordinate: Clutter.BindCoordinate.ALL}));
        global.stage.add_child(this._shade);
        this._direct = true;

        this._item = new Slider(value => {
            this._apply(Math.round(LOW + value * (100 - LOW)));
            if (!this._timer)
                this._timer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, SAVE_MS, () => {
                    this._timer = 0;
                    this._save();
                    return GLib.SOURCE_REMOVE;
                });
        });
        this._indicator = new SystemIndicator();
        this._indicator.quickSettingsItems.push(this._item);
        Main.panel.statusArea.quickSettings.addExternalIndicator(this._indicator, 2);

        this._monitor = Gio.File.new_for_path(FILE).monitor_file(Gio.FileMonitorFlags.WATCH_MOVES, null);
        this._monitor.connect('changed', () => {
            if (!this._timer)              // a finger on the slider wins
                this._load();
        });
        this._load();
        this._write(RUNNING, `${new Gio.Credentials().get_unix_pid()}\n`);
    }

    _load() {
        let level = 100;
        try {
            const [, raw] = GLib.file_get_contents(FILE);
            level = Number(JSON.parse(new TextDecoder().decode(raw)).level);
        } catch (e) {
            if (GLib.file_test(FILE, GLib.FileTest.EXISTS))
                return;                    // half written: the next change brings the whole of it
        }
        if (!Number.isFinite(level))
            return;
        this._apply(Math.round(level));
        this._item.show_level(this._level);
    }

    _apply(level) {
        this._level = Math.max(LOW, Math.min(100, level));
        this._shade.opacity = Math.round(255 * (1 - this._level / 100));
        this._shade.visible = this._level < 100;
        // a full-screen app may be sent straight to the screen, past the shade: not while it is dimmed
        const direct = this._level === 100;
        if (direct !== this._direct) {
            this._direct = direct;
            if (direct)
                Meta.enable_unredirect_for_display(global.display);
            else
                Meta.disable_unredirect_for_display(global.display);
        }
    }

    _save() {
        this._write(FILE, `${JSON.stringify({level: this._level})}\n`);
    }

    _write(path, text) {
        try {
            GLib.file_set_contents(path, text);
        } catch (e) {
            console.error(`deck-brightness: ${e}`);
        }
    }

    disable() {
        if (this._timer) {
            GLib.source_remove(this._timer);
            this._timer = 0;
            this._save();
        }
        this._monitor?.cancel();
        this._apply(100);
        this._shade.destroy();
        this._item.destroy();
        this._indicator.destroy();
        GLib.unlink(RUNNING);
        this._monitor = this._shade = this._item = this._indicator = null;
    }
}
