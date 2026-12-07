// UniSat and Xverse, behind one small interface:
//
//   connect(network) -> { payment: { address, publicKey }, ordinals: { address, publicKey } }
//   sign(psbtBase64, inputs: [{ index, address, sighash? }]) -> signed PSBT (base64), inputs finalized or not
//
// sighash: the market's offers sign SIGHASH_SINGLE (3). UniSat takes it per input (toSignInputs sighashTypes);
// Xverse reads it from the PSBT's own sighash field [verify on mainnet with a small offer]. Either way the page
// reads the signature's sighash byte back and refuses an offer signed any other way (market.js checkSighashes).
//
// Nothing here sees a private key: the wallet signs, the page only builds and checks.
import { base64, hex } from "@scure/base";

const unisatChain = { mainnet: "BITCOIN_MAINNET", regtest: null };

export const WALLETS = {
  unisat: {
    name: "UniSat",
    installed: () => typeof window !== "undefined" && !!window.unisat,
    url: "https://unisat.io/download",
    async connect(network) {
      const u = window.unisat;
      const accounts = await u.requestAccounts();
      if (!accounts?.length) throw new Error("UniSat gave no account");
      const want = unisatChain[network];
      if (want && u.getChain) {
        const chain = await u.getChain();
        if (chain?.enum !== want) {
          if (!u.switchChain) throw new Error(`switch UniSat to Bitcoin mainnet and try again`);
          await u.switchChain(want);
        }
      } else if (want && u.getNetwork) {
        if ((await u.getNetwork()) !== "livenet") await u.switchNetwork("livenet");
      }
      const [address] = await u.getAccounts();
      const publicKey = await u.getPublicKey();
      const acct = { address, publicKey };
      return { payment: acct, ordinals: acct };
    },
    async sign(psbtBase64, inputs) {
      const signedHex = await window.unisat.signPsbt(hex.encode(base64.decode(psbtBase64)), {
        autoFinalized: true,
        toSignInputs: inputs.map((i) => ({ index: i.index, address: i.address, ...(i.sighash ? { sighashTypes: [i.sighash] } : {}) })),
      });
      return base64.encode(hex.decode(signedHex));
    },
  },

  xverse: {
    name: "Xverse",
    installed: () => typeof window !== "undefined" && !!(window.XverseProviders?.BitcoinProvider || window.BitcoinProvider),
    url: "https://www.xverse.app/download",
    provider() {
      return window.XverseProviders?.BitcoinProvider || window.BitcoinProvider;
    },
    async call(method, params) {
      const r = await this.provider().request(method, params);
      if (r?.error) throw new Error(r.error.message || `Xverse refused ${method}`);
      return r.result ?? r;
    },
    async connect() {
      const accounts = await this.call("getAccounts", {
        purposes: ["payment", "ordinals"],
        message: "Reliquary: deposit an asset into a PQSB lock",
      });
      const list = Array.isArray(accounts) ? accounts : accounts.addresses;
      const pick = (p) => list.find((a) => a.purpose === p);
      const payment = pick("payment");
      const ordinals = pick("ordinals");
      if (!payment || !ordinals) throw new Error("Xverse did not share both its payment and ordinals addresses");
      return {
        payment: { address: payment.address, publicKey: payment.publicKey },
        ordinals: { address: ordinals.address, publicKey: ordinals.publicKey },
      };
    },
    async sign(psbtBase64, inputs) {
      const signInputs = {};
      for (const i of inputs) (signInputs[i.address] ||= []).push(i.index);
      const r = await this.call("signPsbt", { psbt: psbtBase64, signInputs, broadcast: false });
      return r.psbt;
    },
  },
};

export function walletError(e) {
  const m = String(e?.message || e || "");
  if (/reject|denied|cancel|user/i.test(m) || e?.code === 4001) return "you declined in the wallet; nothing was sent";
  return m || "the wallet did not answer";
}
