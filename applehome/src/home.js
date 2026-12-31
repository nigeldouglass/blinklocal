/* The accessories Apple Home sees. */

import net from "node:net";

import hap from "@homebridge/hap-nodejs";
import { CameraDelegate } from "./stream.js";

const {
  Accessory, AudioStreamingCodecType, AudioStreamingSamplerate, Bridge, CameraController, Categories, Characteristic,
  H264Level, H264Profile, HAPStatus, HapStatusError, Service, SRTPCryptoSuites, uuid,
} = hap;

/* Movement and subjects are moments, not states: a sensor stays on this
 * long after one, so automations and people notice. */
export const MOTION_MS = 30000;
export const SUBJECT_MS = 60000;

const noAnswer = () => new HapStatusError(HAPStatus.SERVICE_COMMUNICATION_FAILURE);

/* Home refuses names with anything else in them. */
export function goodName(name, instead) {
  const kept = String(name ?? "").replace(/[^\p{L}\p{N}\p{Zs}\u2019'&!._:;()/,-]/gu, " ").replace(/\s+/g, " ")
    .replace(/^[^\p{L}\p{N}]+|[^\p{L}\p{N}]+$/gu, "").slice(0, 64).trim();
  return kept || instead;
}

/* Battery and temperature stay in Home once a camera has reported them:
 * taking a service away and putting it back loses its automations. */
export function remember(before, now) {
  const known = new Map((before?.cameras ?? []).map(c => [c.id, c]));
  return {
    ...now,
    cameras: (now.cameras ?? []).map(c => ({
      ...c,
      has_battery: known.get(c.id)?.has_battery || typeof c.battery_low === "boolean",
      has_temperature: known.get(c.id)?.has_temperature || typeof c.temperature_c === "number",
    })),
    /* Missing while Blink is signed out, which is no reason to go. */
    systems: !now.arming ? [] : now.systems?.length ? now.systems : (before?.systems ?? []).map(s => ({ ...s, armed: null, want: null })),
  };
}

function resolutions() {
  return [[1920, 1080, 30], [1280, 720, 30], [640, 360, 30], [480, 270, 30], [320, 180, 30],
    [1024, 768, 30], [640, 480, 30], [480, 360, 30], [320, 240, 30], [320, 240, 15]];
}

export function streamingOptions(can) {
  const { KHZ_16, KHZ_24 } = AudioStreamingSamplerate;
  const codecs = can.sound === "none" ? null
    : can.sound === "opus" ? [{ type: AudioStreamingCodecType.OPUS, samplerate: [KHZ_16, KHZ_24], audioChannels: 1 }]
      : [{ type: AudioStreamingCodecType.AAC_ELD, samplerate: [KHZ_16], audioChannels: 1 }];
  return {
    supportedCryptoSuites: [SRTPCryptoSuites.AES_CM_128_HMAC_SHA1_80],
    video: {
      codec: {
        profiles: [H264Profile.BASELINE, H264Profile.MAIN, H264Profile.HIGH],
        levels: [H264Level.LEVEL3_1, H264Level.LEVEL3_2, H264Level.LEVEL4_0],
      },
      resolutions: resolutions(),
    },
    ...(codecs ? { audio: { codecs, twoWayAudio: false } } : {}),
  };
}

const portFree = (port, host) => new Promise((resolve, reject) => {
  const s = net.createServer();
  s.once("error", reject);
  s.listen(port, host, () => s.close(resolve));
});

export class Home {
  constructor({ identity, app, can, log, version, localOnly = false, iface }) {
    Object.assign(this, { identity, app, can, log, version, localOnly, iface });
    this.bridge = new Bridge("BlinkLocal", uuid.generate(`blink-bridge:${identity.username}`));
    this.describe(this.bridge, "Bridge", identity.username);
    this.bridge.on("identify", (_paired, cb) => cb());
    this.shown = null;
    this.cameras = new Map();
    this.sensors = new Map();
    this.systems = new Map();
    this.published = false;
    this.reachable = true;
    this.options = { reencode: false };
  }

  describe(accessory, model, serial) {
    accessory.getService(Service.AccessoryInformation)
      .setCharacteristic(Characteristic.Manufacturer, "Blink")
      .setCharacteristic(Characteristic.Model, model || "Camera")
      .setCharacteristic(Characteristic.SerialNumber, serial)
      .setCharacteristic(Characteristic.FirmwareRevision, this.version);
  }

  add(map, id, accessory, entry) {
    this.bridge.addBridgedAccessory(accessory);
    const made = { accessory, timer: null, ...entry };
    map.set(id, made);
    return made;
  }

  drop(map, id) {
    const e = map.get(id);
    map.delete(id);
    clearTimeout(e.timer);
    e.delegate?.closeAll("the camera was taken out of Apple Home");
    this.bridge.removeBridgedAccessory(e.accessory);
  }

  /* state: what the app says to show. Adds, removes and updates. */
  apply(state) {
    const next = remember(this.shown, state);
    this.shown = next;
    this.options.reencode = !!next.reencode;
    const keep = (map, list) => {
      const ids = new Set(list.map(x => x.id));
      for (const id of [...map.keys()]) if (!ids.has(id)) this.drop(map, id);
    };
    keep(this.cameras, next.cameras);
    keep(this.sensors, next.sensors ?? []);
    keep(this.systems, next.systems);
    for (const c of next.cameras) this.camera(c);
    for (const s of next.sensors ?? []) this.sensor(s);
    for (const s of next.systems) this.system(s);
    return next;
  }

  camera(c) {
    let e = this.cameras.get(c.id);
    if (!e) {
      const name = goodName(c.name, `Camera ${c.id}`);
      const accessory = new Accessory(name, uuid.generate(`blink-camera:${c.id}`), Categories.CAMERA);
      this.describe(accessory, c.model, `camera-${c.id}`);
      const motion = accessory.addService(Service.MotionSensor, name);
      const delegate = new CameraDelegate({ app: this.app, can: this.can, camera: c, options: this.options, log: this.log, localOnly: this.localOnly });
      delegate.controller = new CameraController({ cameraStreamCount: 2, delegate, streamingOptions: streamingOptions(this.can) });
      accessory.configureController(delegate.controller);
      e = { accessory, motion, delegate, moving: false };
      this.extras(e, c, name);
      e = this.add(this.cameras, c.id, accessory, e);
    } else this.extras(e, c, e.accessory.displayName);
    e.now = c;
    this.showCamera(e);
  }

  extras(e, c, name) {
    if (c.has_battery && !e.battery) e.battery = e.accessory.addService(Service.Battery, name);
    if (c.has_temperature && !e.temperature) e.temperature = e.accessory.addService(Service.TemperatureSensor, name);
  }

  showCamera(e) {
    const c = e.now, up = this.reachable && c.online;
    /* An error is what Home shows as "No Response". */
    e.motion.updateCharacteristic(Characteristic.MotionDetected, up ? e.moving : noAnswer());
    e.motion.updateCharacteristic(Characteristic.StatusActive, up);
    e.battery?.updateCharacteristic(Characteristic.StatusLowBattery, up && typeof c.battery_low === "boolean" ? Number(c.battery_low) : noAnswer());
    e.temperature?.updateCharacteristic(Characteristic.CurrentTemperature, up && typeof c.temperature_c === "number" ? c.temperature_c : noAnswer());
  }

  sensor(s) {
    let e = this.sensors.get(s.id);
    if (!e) {
      const name = goodName(s.name, "Seen");
      const accessory = new Accessory(name, uuid.generate(`blink-sensor:${s.id}`), Categories.SENSOR);
      this.describe(accessory, "Subject sensor", s.id);
      e = this.add(this.sensors, s.id, accessory, { service: accessory.addService(Service.OccupancySensor, name), on: false });
    }
    this.showSensor(e);
  }

  showSensor(e) {
    e.service.updateCharacteristic(Characteristic.OccupancyDetected, this.reachable ? Number(e.on) : noAnswer());
  }

  system(s) {
    const { SecuritySystemCurrentState: Now, SecuritySystemTargetState: Target } = Characteristic;
    let e = this.systems.get(s.id);
    if (!e) {
      const name = goodName(`${s.name} arming`, "Blink arming");
      const accessory = new Accessory(name, uuid.generate(`blink-system:${s.id}`), Categories.SECURITY_SYSTEM);
      this.describe(accessory, "Arming", `system-${s.id}`);
      const service = accessory.addService(Service.SecuritySystem, name);
      /* Blink is armed or not, so Home, Night and Triggered are left out. */
      service.getCharacteristic(Now).updateValue(Now.DISARMED).setProps({ validValues: [Now.AWAY_ARM, Now.DISARMED] });
      service.getCharacteristic(Target).updateValue(Target.DISARM).setProps({ validValues: [Target.AWAY_ARM, Target.DISARM] })
        .onSet(value => this.arm(s.id, value === Target.AWAY_ARM));
      e = this.add(this.systems, s.id, accessory, { service });
    }
    e.now = s;
    this.showSystem(e);
  }

  showSystem(e) {
    const { SecuritySystemCurrentState: Now, SecuritySystemTargetState: Target } = Characteristic;
    const { armed, want } = e.now, known = this.reachable && typeof armed === "boolean";
    e.service.updateCharacteristic(Now, known ? (armed ? Now.AWAY_ARM : Now.DISARMED) : noAnswer());
    e.service.updateCharacteristic(Target, known ? ((want ?? armed) ? Target.AWAY_ARM : Target.DISARM) : noAnswer());
  }

  /* The app does the arming, with its own checks. Home shows the change
   * as in progress until Blink confirms it. */
  async arm(id, armed) {
    try {
      await this.app.arm(id, armed);
      const e = this.systems.get(id);
      if (e) e.now = { ...e.now, want: armed };
      this.log.info(`Home asked to ${armed ? "arm" : "disarm"}`);
    } catch (e) {
      this.log.warn(`Home could not ${armed ? "arm" : "disarm"}: ${e.message}`);
      setTimeout(() => { const now = this.systems.get(id); if (now) this.showSystem(now); }, 500).unref();
      throw new HapStatusError(HAPStatus.SERVICE_COMMUNICATION_FAILURE);
    }
  }

  event(ev) {
    if (ev.type === "motion") this.pulse(this.cameras.get(ev.camera_id), "moving", MOTION_MS, e => this.showCamera(e));
    if (ev.type === "subject") this.pulse(this.sensors.get(ev.sensor_id), "on", SUBJECT_MS, e => this.showSensor(e));
  }

  pulse(e, key, ms, show) {
    if (!e) return;
    clearTimeout(e.timer);
    e[key] = true;
    show(e);
    e.timer = setTimeout(() => { e[key] = false; show(e); }, ms);
    e.timer.unref();
  }

  setReachable(on) {
    if (on === this.reachable) return;
    this.reachable = on;
    for (const e of this.cameras.values()) this.showCamera(e);
    for (const e of this.sensors.values()) this.showSensor(e);
    for (const e of this.systems.values()) this.showSystem(e);
  }

  paired() { return !!this.bridge._accessoryInfo?.paired(); }

  /* Only while it is waiting to be paired; the code is no use after. */
  setup() {
    return this.published && !this.paired() ? { code: this.identity.code, uri: this.bridge.setupURI() } : undefined;
  }

  async publish() {
    if (this.published) return;
    const { username, code, setupId, port } = this.identity;
    /* HAP-NodeJS reports a port in use where it can't be caught. */
    await portFree(port, this.localOnly ? "127.0.0.1" : undefined).catch(e => {
      throw new Error(e.code === "EADDRINUSE" ? `port ${port} is in use by another program` : e.message);
    });
    await this.bridge.publish({
      username, pincode: code, setupID: setupId, port, category: Categories.BRIDGE, addIdentifyingMaterial: false,
      ...(this.localOnly ? { bind: "127.0.0.1" } : this.iface ? { bind: this.iface } : {}),
    });
    this.published = true;
    this.log.info(`in Apple Home on port ${port} with ${this.cameras.size} cameras, ${this.sensors.size} subject sensors${this.systems.size ? " and arming" : ""}`);
  }

  async unpublish(why) {
    await Promise.all([...this.cameras.values()].map(e => e.delegate.closeAll(why)));
    if (!this.published) return;
    this.published = false;
    await this.bridge.unpublish();
    this.log.info(`left Apple Home: ${why}`);
  }
}
