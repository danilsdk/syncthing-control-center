import type { GatewayCatalog } from "../provider";

export function recipients(catalog: GatewayCatalog) {
  const { topology } = catalog;
  const anchor = topology.participants.find((copy) => copy.relationship === "anchor");
  const peers = topology.participants.filter((copy) => copy.relationship !== "anchor");
  const direct = new Set(catalog.configured_peer_ids);
  const known = new Set(peers.map((copy) => copy.device_id));
  const missing = [...direct].filter((id) => !known.has(id));
  const distinct = new Set(topology.participants.map((copy) => copy.device_id));
  const complete =
    !!anchor &&
    anchor.folder_id === topology.folder_id &&
    anchor.node_id === topology.node_id &&
    anchor.files_available === true &&
    distinct.size === topology.participants.length &&
    missing.length === 0 &&
    topology.participants.every((copy) =>
      copy.device_id &&
      copy.node_id &&
      copy.folder_id &&
      copy.mode &&
      copy.present === true &&
      copy.api_status === "ok" &&
      copy.is_stale === false &&
      (copy === anchor || copy.relationship === "confirmed"),
    );
  const key = complete
    ? JSON.stringify([
        [...direct].sort(),
        topology.participants.map((copy) =>
          JSON.stringify([copy.device_id, copy.node_id, copy.folder_id, copy.mode]),
        ).sort(),
      ])
    : null;
  return { anchor, peers, direct, missing, key };
}
