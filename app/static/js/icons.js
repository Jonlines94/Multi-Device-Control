// ONE icon family: 24px grid, 1.5px stroke, round caps and joins, no fills. Built with
// createElementNS (no markup strings, no innerHTML).
const NS = 'http://www.w3.org/2000/svg';

// Each entry is a list of [tag, attrs] primitives.
const P = (d) => ['path', { d }];
const C = (cx, cy, r) => ['circle', { cx, cy, r }];
const R = (x, y, w, h, rx = 1.5) => ['rect', { x, y, width: w, height: h, rx }];

const SHAPES = {
  overview: [P('M12 3.2l8.8 8.8-8.8 8.8L3.2 12z'), P('M12 8l4 4-4 4-4-4z')],
  devices: [R(3, 4.5, 18, 11.5), P('M8.5 20h7M12 16v4')],
  ipads: [R(5, 2.5, 14, 19, 2.2), P('M11 18.5h2')],
  discovery: [C(12, 12, 8.5), C(12, 12, 4.2), P('M12 12l5.4-5.4'), ['circle', { cx: 12, cy: 12, r: 0.6 }]],
  groups: [P('M12 3.5l8.5 4.5-8.5 4.5L3.5 8z'), P('M3.5 12.2l8.5 4.5 8.5-4.5'), P('M3.5 16.4l8.5 4.5 8.5-4.5')],
  control: [R(7, 2.5, 10, 19, 3), C(12, 8.5, 2.2), P('M9.8 14.5h4.4M9.8 17.5h4.4')],
  applications: [R(4, 4, 6.5, 6.5), R(13.5, 4, 6.5, 6.5), R(4, 13.5, 6.5, 6.5), R(13.5, 13.5, 6.5, 6.5)],
  diagnostics: [P('M3 12.5h4l2.6-7 4.6 13 2.6-6H21')],
  accounts: [C(8.5, 14.5, 3.6), P('M11 12l8-8M16 7l2.5 2.5M13.5 9.5L16 12')],
  settings: [P('M4 7h9M17 7h3M4 17h3M11 17h9'), C(15, 7, 2), C(9, 17, 2)],
  search: [C(10.8, 10.8, 6.3), P('M15.5 15.5L20 20')],
  bell: [P('M6 16.5V11a6 6 0 0112 0v5.5l1.5 1.5h-15z'), P('M10 20.5a2 2 0 004 0')],
  locations: [P('M12 21s6.5-5.6 6.5-11a6.5 6.5 0 00-13 0c0 5.4 6.5 11 6.5 11z'), C(12, 10, 2.3)],
  commissioning: [R(4, 3.5, 16, 17, 2), P('M8 9l2 2 3.5-4M8 15h8')],
  activity: [P('M5 5h14M5 10h14M5 15h9M5 20h6')],
  screenwall: [R(3.5, 3.5, 5, 5, .8), R(9.5, 3.5, 5, 5, .8), R(15.5, 3.5, 5, 5, .8), R(3.5, 9.5, 5, 5, .8), R(9.5, 9.5, 5, 5, .8), R(15.5, 9.5, 5, 5, .8), R(3.5, 15.5, 5, 5, .8), R(9.5, 15.5, 5, 5, .8), R(15.5, 15.5, 5, 5, .8)],
  expand: [P('M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5')],
  plus: [P('M12 5v14M5 12h14')],
  close: [P('M6 6l12 12M18 6L6 18')],
  check: [P('M5 12.5l4.5 4.5L19 7.5')],
  refresh: [P('M20 11a8 8 0 00-14-4.5L4 9M4 4v5h5M4 13a8 8 0 0014 4.5L20 15M20 20v-5h-5')],
  up: [P('M6 14.5l6-6 6 6')],
  down: [P('M6 9.5l6 6 6-6')],
  left: [P('M14.5 6l-6 6 6 6')],
  right: [P('M9.5 6l6 6-6 6')],
  back: [P('M9 7L4.5 11.5 9 16'), P('M4.5 11.5H14a5.5 5.5 0 010 11h-2')],
  home: [P('M4 11l8-7 8 7'), P('M6 9.5V20h12V9.5')],
  play: [P('M8 5.5v13l10-6.5z')],
  pause: [P('M8 5.5v13M16 5.5v13')],
  playpause: [P('M5 6v12l7-6z'), P('M16 6v12M20 6v12')],
  power: [P('M12 3.5v8'), P('M7 6.5a7.5 7.5 0 1010 0')],
  link: [P('M10 14a4 4 0 005.7 0l3-3a4 4 0 00-5.7-5.7l-1 1'), P('M14 10a4 4 0 00-5.7 0l-3 3a4 4 0 005.7 5.7l1-1')],
  edit: [P('M4 20h4L19 9a2.8 2.8 0 00-4-4L4 16z'), P('M13.5 6.5l4 4')],
  grip: [C(9, 7, .7), C(15, 7, .7), C(9, 12, .7), C(15, 12, .7), C(9, 17, .7), C(15, 17, .7)],
  pulse: [P('M3 12.5h4l2.6-7 4.6 13 2.6-6H21')],
  pair: [P('M9 12h6'), C(6, 12, 3), C(18, 12, 3)],
  trash: [P('M4.5 7h15M9.5 7V4.5h5V7M6.5 7l.8 12.5h9.4L17.5 7')],
  more: [C(5.5, 12, .8), C(12, 12, .8), C(18.5, 12, .8)],
  mute: [P('M4 9.5h3.5L12 5.5v13l-4.5-4H4z'), P('M16 9l4 6M20 9l-4 6')],
  volup: [P('M4 9.5h3.5L12 5.5v13l-4.5-4H4z'), P('M15.5 9a4 4 0 010 6M18 6.5a8 8 0 010 11')],
  voldown: [P('M4 9.5h3.5L12 5.5v13l-4.5-4H4z'), P('M15.5 9a4 4 0 010 6')],
};

export function icon(name, size = 16, cls = '') {
  const svg = document.createElementNS(NS, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('width', size); svg.setAttribute('height', size);
  svg.setAttribute('fill', 'none'); svg.setAttribute('stroke', 'currentColor');
  svg.setAttribute('stroke-width', '1.5'); svg.setAttribute('stroke-linecap', 'round'); svg.setAttribute('stroke-linejoin', 'round');
  svg.setAttribute('aria-hidden', 'true');
  if (cls) svg.setAttribute('class', cls);
  for (const [tag, attrs] of SHAPES[name] || []) {
    const el = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
    svg.appendChild(el);
  }
  return svg;
}
