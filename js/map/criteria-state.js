const clone = (value) => structuredClone(value);

export function criteriaEqual(left, right) {
  if (Object.is(left, right)) return true;
  if (typeof left !== 'object' || left === null || typeof right !== 'object' || right === null) {
    return false;
  }
  if (Array.isArray(left) || Array.isArray(right)) {
    if (!Array.isArray(left) || !Array.isArray(right) || left.length !== right.length) return false;
    return left.every((value, index) => criteriaEqual(value, right[index]));
  }
  const leftKeys = Object.keys(left);
  const rightKeys = Object.keys(right);
  if (leftKeys.length !== rightKeys.length) return false;
  return leftKeys.every((key) => Object.hasOwn(right, key) && criteriaEqual(left[key], right[key]));
}

/** Keep editable criteria separate from the snapshot used by the map. */
export function createCriteriaState(initialCriteria) {
  let draft = clone(initialCriteria);
  let applied = clone(initialCriteria);

  const snapshot = () => ({
    draft: clone(draft),
    applied: clone(applied),
    pending: !criteriaEqual(draft, applied),
    changedCriteria: Object.keys(draft).filter((name) => !criteriaEqual(draft[name], applied[name])),
  });

  return {
    getDraft: () => clone(draft),
    getApplied: () => clone(applied),
    getSnapshot: snapshot,
    hasPendingChanges: () => !criteriaEqual(draft, applied),
    stage(name, patch) {
      if (!Object.hasOwn(draft, name)) throw new Error('Critère inconnu : ' + name);
      draft[name] = { ...draft[name], ...patch };
      return snapshot();
    },
    apply() {
      const changed = !criteriaEqual(draft, applied);
      if (changed) applied = clone(draft);
      return { ...snapshot(), changed };
    },
  };
}
