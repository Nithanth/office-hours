(() => {
  const source = document.querySelector('#lesson-source');
  const editor = document.querySelector('#lesson-editor');
  const scenes = document.querySelector('#lesson-scenes');
  const status = document.querySelector('#lesson-status');
  const planStatus = document.querySelector('#lesson-plan-status');
  const add = document.querySelector('#lesson-add');
  const remove = document.querySelector('#lesson-remove');
  const output = document.querySelector('#lesson-output');
  const empty = document.querySelector('#lesson-empty');
  const sourcePdf = document.querySelector('.lesson-studio').dataset.sourcePdf;
  const paperChoices = document.querySelector('#lesson-source-papers');
  if (paperChoices) {
    const syncSource = () => {
      const selected = source.elements.source_mode.value === 'papers';
      paperChoices.hidden = !selected;
      paperChoices.disabled = !selected;
    };
    source.elements.source_mode.addEventListener('change', syncSource);
    syncSource();
  }
  if (source.elements.focus) {
    try {
      const key = 'oh-lesson-draft:' + location.pathname + location.search;
      const draft = sessionStorage.getItem(key);
      if (draft) source.elements.focus.value = draft;
      sessionStorage.removeItem(key);
    } catch (_) { /* The default focus is already in the form. */ }
  }
  let lessonQuestion = "";
  let pageImages = {};
  const drawings = new WeakMap();
  function rollingWheel() {
    const radius = 0.79, floor = 0.285, start = 0.083;
    const rx = radius / 12.4, ry = radius / 5.05, cy = floor + ry;
    const halfTurn = Math.PI * rx, top = start + halfTurn, contact = top + halfTurn;
    function circle(x, y, r) {
      return Array.from({length:32}, (_, i) => {
        const angle = 2 * Math.PI * i / 32;
        return [x + r * Math.cos(angle) / 12.4, y + r * Math.sin(angle) / 5.05];
      });
    }
    function label(id, words, x, y) {
      return {id, kind:'label', points:[[x,y]], label:words, color:'gold', visible:false};
    }
    const objects = [
      {id:'ground', kind:'path', points:[[0.01,floor],[0.986,floor]], color:'muted'},
      {id:'rim', kind:'region', points:circle(start,cy,radius), color:'blue', smooth:true},
      {id:'spoke1', kind:'path', points:[[start-rx,cy],[start+rx,cy]]},
      {id:'spoke2', kind:'path', points:[[start,floor],[start,cy+ry]]},
      {id:'pin', kind:'region', points:circle(start,floor,0.095), color:'gold', smooth:true, visible:false},
      label('topnote','Fastest here',top,cy+ry+0.13),
      label('contact','Instantly at rest',contact,floor-0.13),
      label('name','Cycloid',contact+0.05,0.90)
    ];
    function roll(x, turns, ink) {
      return ['rim','spoke1','spoke2'].map(object => {
        const move = {object, to:[x,cy], turns};
        if (object === 'rim') move.ink = ink;
        return move;
      });
    }
    const beats = [
      {cue:'Mark a point', show:['pin']},
      {cue:'Watch it roll', hide:['pin'], move:roll(top,-0.5,[start,floor]), duration:4},
      {cue:'At the top', show:['topnote'], equation:['top speed','=','v','+','v','=','2v']},
      {cue:'Keep rolling', hide:['topnote'], move:roll(contact,-0.5,[top,cy+ry]), duration:3.7},
      {cue:'At the floor', show:['contact'], equation:['contact speed','=','v','−','v','=','0']},
      {cue:'One more turn', hide:['contact'], show:['name'], move:roll(contact+2*halfTurn,-1,[contact,floor]), duration:6,
        equation:['distance per turn','=','2πr']}
    ];
    return {kind:'manim', title:'The point on the rim', source:'Geometric construction · wheel rolling without slipping',
      narration:'Mark a point where a wheel touches the floor. Does it draw a circle? Watch it roll without slipping. The axle moves right while the wheel turns. At the top, the two velocities add: the point moves twice as fast as the axle. Keep rolling and follow the ink back down. At the floor, the two velocities cancel for an instant. That makes the sharp tip. One more turn draws the next arch. This curve has a name: the cycloid.',
      cue:'Watch it roll', panels:[{type:'illustration', heading:'What curve does a rolling wheel draw?', objects, beats}]};
  }

  function field(parent, name, title, value, type = 'input') {
    const label = document.createElement('label');
    label.textContent = title;
    const input = document.createElement(type);
    if (type === 'select') {
      for (const kind of ['prediction', 'sequence', 'comparison', 'network']) input.add(new Option(kind, kind));
    }
    input.name = name;
    input.value = value;
    input.required = true;
    label.append(input);
    parent.append(label);
    return input;
  }

  function previewFigure(parent, panel, page, sourceLabel) {
    if (!page) return;
    const canvas = document.createElement('canvas');
    canvas.className = 'lesson-figure-preview';
    canvas.setAttribute('role', 'img');
    canvas.setAttribute('aria-label', panel.heading + ' from ' + sourceLabel);
    const image = new Image();
    image.onload = () => {
      const [left, top, right, bottom] = panel.crop;
      const width = image.width * (right - left);
      const height = image.height * (bottom - top);
      const scale = Math.min(1, 900 / width, 420 / height);
      canvas.width = Math.max(1, Math.round(width * scale));
      canvas.height = Math.max(1, Math.round(height * scale));
      const ctx = canvas.getContext('2d');
      ctx.drawImage(image, image.width * left, image.height * top, width, height, 0, 0, canvas.width, canvas.height);
      for (const trace of panel.traces || []) {
        ctx.beginPath();
        trace.points.forEach(([x, y], i) => {
          if (i === 0) ctx.moveTo(x * canvas.width, y * canvas.height);
          else ctx.lineTo(x * canvas.width, y * canvas.height);
        });
        ctx.strokeStyle = '#116da0';
        ctx.lineWidth = 3;
        ctx.stroke();
      }
      if (panel.detail) {
        const [x, y, x2, y2] = panel.detail;
        ctx.strokeStyle = '#168b71';
        ctx.lineWidth = 3;
        ctx.strokeRect(x * canvas.width, y * canvas.height, (x2 - x) * canvas.width, (y2 - y) * canvas.height);
      }
    };
    image.src = page;
    parent.append(canvas);
  }

  function edit(board) {
    pageImages = board.source_pages || {};

    lessonQuestion = board.question || "";
    empty.hidden = true;
    editor.hidden = false;
    scenes.replaceChildren();
    board.scenes.forEach((scene, i) => appendScene(scene, board.source_pages, i === 0));
  }

  function usesSourcePage(panel) {
    return panel.type === 'paper_figure' || (panel.type === 'canvas' && panel.images.length > 0);
  }

  function appendScene(scene, sourcePages, open) {
    const i = scenes.children.length;
    const card = document.createElement('details');
    card.open = open;
    const summary = document.createElement('summary');
    const updateTitle = title => { summary.textContent = (i + 1) + '. ' + (title || 'Untitled scene'); };
    updateTitle(scene.title);
    card.append(summary);
    const title = field(card,'title','Scene title',scene.title);
    title.maxLength = 64;
    title.oninput = () => updateTitle(title.value);
    if (scene.kind === 'manim') {
      drawings.set(card, scene);
      scene.panels.forEach((panel, index) => {
        const graphic = document.createElement('details');
        const title = document.createElement('summary');
        title.textContent = panel.heading;
        graphic.append(title);
        if (panel.type === 'paper_figure') previewFigure(graphic, panel, sourcePages?.[scene.source], scene.source);
        const name = 'panel-' + index + '-';
        const heading = field(graphic, name+'heading', 'Graphic heading', panel.heading);
        heading.maxLength = panel.type === 'illustration' ? 80 : 42;
        heading.oninput = () => {title.textContent = heading.value || 'Graphic';};
        if (panel.type === 'paper_figure') {
          (panel.traces || []).forEach((trace, i) => {
            field(graphic, name+'trace-'+i, 'Voice cue · trace '+(i+1), trace.cue).maxLength = 450;
          });
        }
        if (panel.type === 'canvas') {
          panel.images.forEach(image => previewFigure(graphic, {...image, heading:panel.heading}, sourcePages?.[scene.source], scene.source));
          panel.cues.forEach((cue, i) => {
            field(graphic, name+'canvas-'+i, 'Animation cue '+(i+1), cue).maxLength = 42;
          });
        }
        if (panel.type === 'sampled_field') {
          panel.sweeps.forEach((sweep, i) => {
            field(graphic, name+'sweep-'+i, 'Voice cue · '+sweep.mode+' to x = '+sweep.to_x, sweep.cue).maxLength = 450;
          });
        }
        if (panel.type === 'illustration') {
          panel.beats.forEach((beat, i) => {
            const actions = ['show','hide','flow','highlight','morph']
              .filter(action => beat[action]?.length)
              .map(action => action + ' ' + beat[action].join(', ')).join(' · ');
            const motion = (beat.move || []).map(m => 'move ' + m.object).join(', ');
            const formula = beat.equation?.map(term => typeof term === 'string' ? term : term.numerator+'/'+term.denominator).join(' ');
            field(graphic, name+'beat-'+i, 'Voice cue · '+[actions, motion, formula].filter(Boolean).join(' · '), beat.cue).maxLength = 450;
          });
        }
        if (panel.type === 'bars') {
          field(graphic, name+'labels', 'Bar labels · one per line', panel.labels.join('\n'), 'textarea');
          field(graphic, name+'values', 'Starting values · comma-separated', panel.values.join(', '));
          field(graphic, name+'after', 'Ending values · optional', panel.after?.join(', ') || '').required = false;
        }
        card.append(graphic);
      });
      if (!['sampled_field','illustration','canvas'].includes(scene.panels[0].type) && !scene.panels[0].traces?.length) {
        field(card, 'cue', 'Words that start the animation', scene.cue).required = false;
      }
    } else {
      const kind = field(card,'kind','Visual',scene.kind,'select');
      const labels = field(card,'labels','Visual labels · one per line',scene.labels.join('\n'),'textarea');
      labels.rows = 3;
      const values = field(card,'values','Comparison values · comma-separated',scene.values.join(', '));
      const dropped = field(card,'dropped','Dropped units · numbered from 1 across layers', (scene.dropped || []).join(', '));
      dropped.required = false;
      function toggle() {
        values.parentElement.firstChild.textContent = kind.value === 'network' ? 'Layer sizes · comma-separated' : 'Comparison values · comma-separated';
        values.parentElement.hidden = !['comparison','network'].includes(kind.value);
        dropped.parentElement.hidden = kind.value !== 'network';
        values.disabled = values.parentElement.hidden;
      }
      toggle();
      kind.onchange = toggle;
    }
    field(card,'narration','Narration',scene.narration,'textarea').maxLength = 450;
    const reference = field(card,'source','Source reference',scene.source);
    reference.maxLength = 90;
    reference.readOnly = Boolean(scene.panels?.some(usesSourcePage));
    const figure = document.createElement('details');
    const toggleFigure = document.createElement('summary');
    toggleFigure.textContent = 'Check source page';
    const image = document.createElement('img');
    figure.append(toggleFigure, image);
    card.append(figure);
    function showSource() {
      const url = sourcePages?.[reference.value];
      figure.hidden = !url;
      if (url) { image.src = url; image.alt = reference.value; }
    }
    reference.oninput = showSource;
    showSource();
    scenes.append(card);
    updateSceneActions();
    return card;
  }

  function updateSceneActions() {
    add.hidden = drawings.has(scenes.firstElementChild) || scenes.children.length >= 6;
    remove.hidden = scenes.children.length < 2;
  }

  function blankScene() {
    return {title:'', kind:'sequence', labels:[], values:[], source:'', narration:''};
  }

  document.querySelector('#lesson-manual').onclick = () => {
    planStatus.textContent = '';
    edit({scenes:[blankScene()]});
    scenes.querySelector('input').focus();
  };
  add.onclick = () => appendScene(blankScene(), {}, true).querySelector('input').focus();
  remove.onclick = () => {
    scenes.lastElementChild.remove();
    updateSceneActions();
    add.focus();
  };
  editor.addEventListener('invalid', event => {
    event.target.closest('details').open = true;
  }, true);

  function read() {
    const figurePages = {};
    return {question:lessonQuestion, source_pages:figurePages, scenes: Array.from(scenes.children, card => {
      const get = name => card.querySelector('[name="'+name+'"]').value.trim();
      const directed = drawings.get(card);
      if (directed) {
        if (directed.panels.some(usesSourcePage)) {
          figurePages[directed.source] = pageImages[directed.source];
        }
        const panels = directed.panels.map((panel, index) => {
          const name = 'panel-' + index + '-';
          const updated = {...panel, heading:get(name+'heading')};
          if (panel.type === 'paper_figure' && panel.traces?.length) {
            updated.traces = panel.traces.map((trace, i) => ({...trace, cue:get(name+'trace-'+i)}));
          }
          if (panel.type === 'sampled_field') {
            updated.sweeps = panel.sweeps.map((sweep, i) => ({...sweep, cue:get(name+'sweep-'+i)}));
          }
          if (panel.type === 'canvas') {
            updated.cues = panel.cues.map((_, i) => get(name+'canvas-'+i));
          }
          if (panel.type === 'illustration') {
            updated.beats = panel.beats.map((beat, i) => ({...beat, cue:get(name+'beat-'+i)}));
          }
          if (panel.type === 'bars') {
            updated.labels = get(name+'labels').split('\n').map(s => s.trim());
            const numbers = value => value.split(',').map(s => s.trim() ? Number(s) : NaN);
            updated.values = numbers(get(name+'values'));
            updated.after = get(name+'after') ? numbers(get(name+'after')) : [];
            if ([...updated.values, ...updated.after].some(n => !Number.isFinite(n))) {
              throw Error('Enter a number for each bar, separated by commas.');
            }
          }
          return updated;
        });
        return {...directed, panels, title:get('title'), cue:(['illustration','sampled_field','canvas'].includes(panels[0].type) || panels[0].traces?.length) ? directed.cue : get('cue'), narration:get('narration'), source:get('source')};
      }
      const labels = get('labels').split('\n').map(x => x.trim()).filter(Boolean);
      if (labels.length < 2 || labels.length > (get('kind') === 'network' ? 4 : 3) || labels.some(x => x.length > 32)) {
        card.open = true;
        throw Error('Use two or three labels (up to four for networks) of up to 32 characters in each scene.');
      }
      return {title:get('title'),kind:get('kind'),labels,
        dropped:get('kind') === 'network' && get('dropped') ? get('dropped').split(',').map(Number) : [],
        values:['comparison','network'].includes(get('kind')) ? get('values').split(',').map(Number) : [],
        narration:get('narration'),source:get('source')};
    })};
  }

  async function api(path, options) {
    const response = await fetch(path,options);
    const data = await response.json();
    if (!response.ok) throw Error(typeof data.detail === 'string' ? data.detail : 'Check the fields in your storyboard and try again.');
    return data;
  }
  function busy(value) {
    for (const button of document.querySelectorAll('.lesson-studio button')) button.disabled = value;
  }
  document.querySelector('#lesson-example')?.addEventListener('click', () => edit({scenes:[rollingWheel()]}));
  source.onsubmit = async event => {
    event.preventDefault();
    if (paperChoices && !paperChoices.disabled) {
      const count = paperChoices.querySelectorAll('input:checked').length;
      if (count < 1 || count > 3) {
        planStatus.textContent = 'Choose one to three papers.';
        paperChoices.querySelector('input').focus();
        return;
      }
    }
    busy(true);
    planStatus.textContent = 'Reading the source and planning scenes…';
    try {
      const data = new FormData(source);
      if (!data.get('pdf')?.size) data.delete('pdf');
      if (!data.get('page')) data.delete('page');
      const board = await api('/api/lessons/plan',{method:'POST',body:data});
      edit(board);
      output.querySelector('video').pause();
      output.hidden = true;
      history.replaceState(null, '', location.pathname + location.search);
      status.textContent = '';
      planStatus.textContent = 'Storyboard ready for review.';
      if (event.submitter?.value === 'film') {
        planStatus.textContent = 'Scenes ready. Rendering your video…';
        await renderBoard();
        planStatus.textContent = '';
      } else {
        document.querySelector('#lesson-board-title').focus();
      }
    } catch (error) {planStatus.textContent = error.message; status.textContent = '';} finally {busy(false);}
  };
  async function playback(id) {
    status.textContent = 'Rendering narration and animation…';
    while (true) {
      const job = await api('/api/lessons/'+id);
      if (job.state === 'failed') throw Error(job.detail || 'Render failed. Check the storyboard and retry.');
      if (job.state === 'ready') {
        if (editor.hidden) {
          edit(job.board);
          if (source.elements.focus && lessonQuestion) source.elements.focus.value = lessonQuestion;
        }
        const transcript = document.querySelector('#lesson-transcript');
        transcript.replaceChildren();
        for (const scene of job.board.scenes) {
          const title = document.createElement('h3');
          title.textContent = scene.title;
          const text = document.createElement('p');
          text.textContent = scene.narration;
          const page = sourcePdf && scene.source.match(/\bPDF page (\d+)\b/);
          const reference = document.createElement(page ? 'a' : 'small');
          reference.textContent = scene.source;
          if (page) {
            reference.href = sourcePdf + '#page=' + page[1];
            reference.target = '_blank';
            reference.rel = 'noopener noreferrer';
          }
          transcript.append(title, text, reference);
        }
        break;
      }
      await new Promise(resolve => setTimeout(resolve,1500));
    }
    const url = '/api/lessons/'+id+'/video';
    output.querySelector('video').src = url;
    output.querySelector('a').href = url;
    output.hidden = false;
    output.querySelector('h2').focus();
    status.textContent = 'Video ready. Available for 24 hours.';
  }
  async function renderBoard() {
    const board = read();
    const scope = new URLSearchParams();
    for (const key of ['paper_id','topic_id','report_id','url']) {
      if (source.elements[key]) scope.set(key, source.elements[key].value);
    }
    const job = await api('/api/lessons/render?' + scope,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(board)});
    history.replaceState(null, "", "#" + job.id);
    output.querySelector('video').pause();
    output.hidden = true;
    await playback(job.id);
  }
  editor.onsubmit = async event => {
    event.preventDefault(); busy(true);
    try {
      await renderBoard();
    } catch (error) {status.textContent = error.message;} finally {busy(false);}
  };
  window.addEventListener('hashchange', () => location.reload());
  if (/^#[a-f0-9-]{36}$/.test(location.hash)) {
    busy(true);
    playback(location.hash.slice(1)).catch(e => {status.textContent=e.message;}).finally(() => busy(false));
  }
})();
