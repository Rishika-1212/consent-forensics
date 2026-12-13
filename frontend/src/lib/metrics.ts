/** Classification metrics derived from a confusion matrix (rows = truth, columns = prediction). */

export interface ClassScore {
  precision: number;
  recall: number;
  f1: number;
  support: number;
}

export function classScores(matrix: number[][]): ClassScore[] {
  const n = matrix.length;
  return matrix.map((row, i) => {
    const tp = row[i] ?? 0;
    const support = row.reduce((a, b) => a + b, 0);
    let predicted = 0;
    for (let r = 0; r < n; r++) predicted += matrix[r]?.[i] ?? 0;
    const precision = predicted === 0 ? 0 : tp / predicted;
    const recall = support === 0 ? 0 : tp / support;
    const f1 = precision + recall === 0 ? 0 : (2 * precision * recall) / (precision + recall);
    return { precision, recall, f1, support };
  });
}

/** Macro-F1 over the first `classCount` classes (excludes trailing "no pattern" classes). */
export function macroF1(matrix: number[][], classCount = matrix.length): number {
  const scores = classScores(matrix).slice(0, classCount);
  if (scores.length === 0) return 0;
  return scores.reduce((sum, s) => sum + s.f1, 0) / scores.length;
}

export function accuracy(matrix: number[][]): number {
  let correct = 0;
  let total = 0;
  matrix.forEach((row, i) => {
    row.forEach((value, j) => {
      total += value;
      if (i === j) correct += value;
    });
  });
  return total === 0 ? 0 : correct / total;
}
