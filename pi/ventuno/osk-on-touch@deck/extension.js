// Chromium tells the shell a text box has focus once, when it takes focus, and never again on a tap. On Wayland
// the shell raises its keyboard only on a second request, so in a Chromium window (the Dispatcher) it never
// came up. This raises it after a touch that ends with a text box focused.
import GLib from 'gi://GLib';
import Clutter from 'gi://Clutter';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const SETTLE_MS = 250;   // the app focuses the box, and says so, just after the finger lifts

export default class OskOnTouch extends Extension {
    enable() {
        this._skip = false;
        this._timer = 0;
        this._id = global.stage.connect('captured-event', (_stage, event) => {
            try {
                const type = event.type();
                if (type === Clutter.EventType.TOUCH_BEGIN) {
                    // a touch on the keyboard itself, or one that may be hiding it, must not bring it back
                    const actor = global.stage.get_event_actor(event);
                    this._skip = !!Main.keyboard.visible ||
                        (!!actor && Main.layoutManager.keyboardBox.contains(actor));
                } else if (type === Clutter.EventType.TOUCH_END && !this._skip) {
                    this._later();
                }
            } catch (e) {
                console.error(`osk-on-touch: ${e}`);
            }
            return Clutter.EVENT_PROPAGATE;
        });
    }

    _later() {
        if (this._timer)
            GLib.source_remove(this._timer);
        this._timer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, SETTLE_MS, () => {
            this._timer = 0;
            try {
                if (Main.inputMethod.currentFocus && !Main.keyboard.visible)
                    Main.keyboard.open(Main.layoutManager.focusIndex);
            } catch (e) {
                console.error(`osk-on-touch: ${e}`);
            }
            return GLib.SOURCE_REMOVE;
        });
    }

    disable() {
        if (this._id)
            global.stage.disconnect(this._id);
        if (this._timer)
            GLib.source_remove(this._timer);
        this._id = this._timer = 0;
    }
}
