// Decorative Jaipur-inspired palace elevation, drawn at the display's pixel density.
const canvas = document.querySelector(".cityscape");
const ink = canvas.getContext("2d");
const palette = {
  bulletin: ["#f6d8a4", "#ce795f", "#9b5142", "#fff0ce", "#344e48"],
  neighborhood: ["#f9cf91", "#949db9", "#596789", "#edeaf3", "#34476c"],
  operations: ["#426e81", "#325163", "#223b4e", "#90c2cb", "#162c3e"],
  heatmap: ["#f7b267", "#b4533a", "#7b2f25", "#ffe3c4", "#2d1b18"],
  ask: ["#f3d9a8", "#5d7f9a", "#3c566d", "#e7eef4", "#1f3343"],
  warning: ["#f4c95d", "#a45a2a", "#6e3a1c", "#fff2d1", "#2b1d12"]
};

function drawCityscape() {
  if (!ink) return;
  const scale = Math.min(window.devicePixelRatio || 1, 3);
  canvas.width = Math.round(530 * scale);
  canvas.height = Math.round(190 * scale);
  ink.setTransform(scale, 0, 0, scale, 0, 0);
  const [sun, plaster, shadow, trim, opening] = palette[document.body.dataset.concept];
  function rect(x, y, w, h, color) {
    ink.fillStyle = color;
    ink.fillRect(x, y, w, h);
  }
  function arch(x, base, width, height, color) {
    const top = base - height;
    ink.fillStyle = color;
    ink.beginPath();
    ink.moveTo(x, base);
    ink.lineTo(x, top + height * .37);
    ink.quadraticCurveTo(x, top + height * .14, x + width / 2, top);
    ink.quadraticCurveTo(x + width, top + height * .14, x + width, top + height * .37);
    ink.lineTo(x + width, base);
    ink.fill();
  }
  ink.fillStyle = sun;
  ink.beginPath();
  ink.arc(365, 67, 46, 0, Math.PI * 2);
  ink.fill();
  for (let row = 0; row < 3; row++) {
    const count = 9 - row * 2;
    const base = 186 - row * 43;
    for (let col = 0; col < count; col++) {
      const x = 12 + (row + col) * 55;
      rect(x, base - 37, 55, 42, plaster);
      rect(x + 1, base - 34, 2, 33, trim);
      arch(x + 12, base - 4, 30, 32, trim);
      arch(x + 15, base - 4, 24, 28, opening);
      rect(x + 25, base - 22, 3, 18, shadow);
      rect(x - 2, base - 40, 59, 4, shadow);
      rect(x, base - 42, 55, 2, trim);
      if (row === 2 || col === 0 || col === count - 1) {
        arch(x + 6, base - 42, 43, 17, plaster);
        rect(x + 26, base - 64, 2, 8, shadow);
      }
    }
  }
  rect(0, 186, 530, 4, shadow);
}
drawCityscape();
