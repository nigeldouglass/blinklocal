/* For tests: nothing is announced on the network and only this computer
 * can connect. HAP-NodeJS has no switch for either, so both are replaced
 * here, before anything is published. */

import { createRequire } from "node:module";
import { EventEmitter } from "node:events";

import hap from "@homebridge/hap-nodejs";

export function stayLocal() {
  const near = createRequire(import.meta.resolve("@homebridge/hap-nodejs"));
  const ciao = near("@homebridge/ciao");
  const responder = () => ({
    createService: () => Object.assign(new EventEmitter(), {
      updatePort() {}, async advertise() {}, updateTxt() {}, async destroy() {},
    }),
    async shutdown() {},
  });
  ciao.getResponder = responder;
  if (ciao.default) ciao.default.getResponder = responder;
  const before = hap.Accessory.parseBindOption;
  if (typeof before !== "function") throw new Error("this version of HAP-NodeJS can't be kept local");
  hap.Accessory.parseBindOption = () => ({ serverAddress: "127.0.0.1", serviceDisableIpv6: true });
  if (ciao.getResponder !== responder) throw new Error("announcing on the network could not be turned off");
}
