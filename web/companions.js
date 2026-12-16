/* Original articulated SVG characters. All animation happens inside a fixed viewBox.
 * Shared colour definitions are mounted once per document, including the preview. */
(function (root) {
  'use strict';
  const FriendColors = {
    template: `<svg class="svg-defs" aria-hidden="true" width="0" height="0"><defs>
      <linearGradient id="tt-skin" x2="0" y2="1"><stop stop-color="#ffdebd"/><stop offset=".42" stop-color="#ffefd6"/><stop offset="1" stop-color="#ffe2c3"/></linearGradient>
      <linearGradient id="tt-hood" x1=".22" y1=".02" x2=".68" y2="1"><stop stop-color="#caffdd"/><stop offset=".46" stop-color="#8be8bd"/><stop offset=".82" stop-color="#60cfa8"/><stop offset="1" stop-color="#40ad94"/></linearGradient>
      <linearGradient id="tt-coat" x2=".18" y2="1"><stop stop-color="#56bda0"/><stop offset=".45" stop-color="#9ef4c4"/><stop offset="1" stop-color="#5ed4a7"/></linearGradient>
      <linearGradient id="tt-hair" x2=".18" y2="1"><stop stop-color="#a86641"/><stop offset=".45" stop-color="#78452f"/><stop offset="1" stop-color="#4a2c26"/></linearGradient>
      <linearGradient id="tt-iris" x2="0" y2="1"><stop stop-color="#392421"/><stop offset=".66" stop-color="#68412b"/><stop offset="1" stop-color="#b16f35"/></linearGradient>
      <radialGradient id="tt-blush"><stop stop-color="#ff8b73" stop-opacity=".80"/><stop offset="1" stop-color="#ff9c7a" stop-opacity="0"/></radialGradient>
      <linearGradient id="ly-hair" x1=".25" y1="0" x2=".7" y2="1"><stop stop-color="#254750"/><stop offset=".3" stop-color="#37636b"/><stop offset=".68" stop-color="#234754"/><stop offset="1" stop-color="#497a7d"/></linearGradient>
      <linearGradient id="ly-tail" x1=".3" y1=".2" x2=".53" y2="1"><stop stop-color="#192e40"/><stop offset=".59" stop-color="#316572"/><stop offset=".87" stop-color="#4faaa1"/><stop offset="1" stop-color="#a8f5cd"/></linearGradient>
      <linearGradient id="ly-ribbon" x2=".4" y2="1"><stop stop-color="#fffdeb"/><stop offset=".6" stop-color="#fff1cf"/><stop offset="1" stop-color="#e6b87b"/></linearGradient>
      <linearGradient id="ly-dress" x2="1" y2=".18"><stop stop-color="#247168"/><stop offset=".4" stop-color="#4fb391"/><stop offset=".68" stop-color="#408f82"/><stop offset="1" stop-color="#1e595d"/></linearGradient>
      <linearGradient id="ly-iris" x2="0" y2="1"><stop stop-color="#15384b"/><stop offset=".5" stop-color="#147c79"/><stop offset="1" stop-color="#8df1bb"/></linearGradient>
      <linearGradient id="ly-sleeve" x2="0" y2="1"><stop stop-color="#fffff8"/><stop offset=".7" stop-color="#f5f2de"/><stop offset="1" stop-color="#d2dabc"/></linearGradient>
    </defs></svg>`,
  };

  const hood = `
    <g stroke="#274e45" stroke-width="3.2">
      <g class="tt-feet">
        <g v-for="side in [0,1]" :key="side" :transform="side?'translate(160,0) scale(-1,1)':''">
          <g :class="side?'tt-step-r':'tt-step-l'">
            <path d="M56 142L56 164Q63 171 75 165L77 142" fill="#ffdeb9"/>
            <path d="M56 155Q65 160 75 156L75 169H55Z" fill="#fffbe6" stroke-width="2.3"/>
            <path d="M55 162Q65 165 74 161Q78 165 76 175Q75 179 65 179H51Q44 178 46 172Q47 166 55 162Z" fill="#63c39b"/>
            <path d="M46 173Q62 175 76 173L76 176Q74 179 60 179H51Q46 178 46 173Z" fill="#fffce7" stroke-width="2"/>
            <path d="M54 166L60 168M59 164L65 166" fill="none" stroke="#fffce7" stroke-width="2.4"/>
          </g>
        </g>
        <path d="M53 134L51 149Q61 154 77 153L80 148L83 153Q100 155 109 148L106 132" fill="#384f50"/>
      </g>
      <g class="tt-body">
        <path d="M59 98Q52 105 50 121L46 139Q67 149 110 141L107 109L98 97" fill="url(#tt-coat)"/>
        <path d="M49 134Q71 141 109 135L109 143Q77 152 48 142Z" fill="#57bea0" stroke-width="2.3"/>
        <path d="M59 111Q80 125 103 111L101 103L56 103Z" fill="#369f86" stroke="none"/>
        <path d="M68 108L67 122M92 108L93 122" stroke="#fffce1" stroke-width="3.5"/>
        <path d="M63 133Q60 126 68 125Q72 118 78 122Q86 117 91 126Q99 127 96 133Q86 136 63 133Z" fill="#fffde9" stroke="#459e80" stroke-width="1.8"/>
        <path d="M75 128v1.4M85 128v1.4" stroke="#3a715e" stroke-width="2.1"/>
        <g v-for="side in [0,1]" :key="side" :transform="side?'translate(160,0) scale(-1,1)':''">
          <g :class="['tt-arm',side?'tt-right':'tt-left']">
            <path d="M36 132Q31 138 35 143Q41 150 47 143Q50 141 49 135L46 130" fill="url(#tt-skin)" stroke="#593c31" stroke-width="2.5"/>
            <path d="M49 136Q41 138 33 132Q29 123 43 110Q52 99 61 106Q66 112 56 126Z" fill="url(#tt-coat)"/>
            <path d="M34 126Q40 131 52 131L49 137Q39 139 32 132Z" fill="#52c29d" stroke-width="2"/>
            <path d="M37 121Q39 115 47 110" stroke="#ddffe4" fill="none" stroke-width="3"/>
          </g>
        </g>
      </g>
      <g class="tt-head">
        <path d="M22 62Q14 41 30 27Q42 15 59 18C73 6 99 9 111 19Q133 20 140 41Q144 49 138 67C151 92 127 112 106 111Q81 117 53 111C25 113 10 91 22 62Z" fill="url(#tt-hood)" stroke-width="3.8"/>
        <path d="M22 55Q23 27 43 24Q54 20 61 22C73 10 100 12 109 23Q126 24 134 38" fill="none" stroke="#e7ffe5" stroke-width="5.3"/>
        <path d="M27 42Q32 30 45 28M51 27L55 27" fill="none" stroke="#fbfff2" stroke-width="3.6"/>
        <g class="tt-sprout">
          <path d="M78 17C60 19 55 5 60 4Q73 2 78 15Z" fill="#79c77c" stroke-width="2.8"/>
          <path d="M78 17C82 2 96 2 99 6Q94 20 78 17Z" fill="#bde976" stroke-width="2.8"/>
          <path d="M78 17L78 21" stroke-width="3"/>
        </g>
        <path d="M23 70Q24 47 46 38Q68 29 98 34Q138 38 137 74Q137 111 80 111C35 111 22 94 23 70Z" fill="#faffed" stroke="#348b70" stroke-width="2.7"/>
        <path d="M30 68Q31 44 62 40Q110 31 126 59Q143 105 81 105Q24 105 30 68Z" fill="url(#tt-skin)" stroke="#503126" stroke-width="2.8"/>
        <path d="M34 73Q40 64 51 59Q53 65 48 70Q66 68 74 56Q80 67 97 66Q92 61 93 56Q100 67 117 68Q114 65 114 61Q120 65 125 76" fill="none" stroke="#f2bd92" stroke-width="3.4"/>
        <path d="M32 79C21 52 48 37 74 38C97 36 131 41 129 72L125 80L120 69Q113 65 112 59Q111 63 115 68Q99 67 91 55Q91 61 96 65Q83 65 74 54C70 62 61 66 49 68Q55 61 53 56Q46 65 39 66L36 76Z" fill="url(#tt-hair)" stroke="#4d3029" stroke-width="2.9"/>
        <path d="M42 53Q46 48 56 46M61 45L68 44M96 45L102 47" stroke="#d69a62" stroke-width="3.5" fill="none"/>
        <path d="M110 47L119 55M106 50L113 57" stroke="#ffd576" stroke-width="3.4" fill="none"/>
        <g class="tt-face">
          <ellipse cx="45" cy="88" rx="13" ry="7" fill="url(#tt-blush)" stroke="none"/>
          <ellipse cx="115" cy="88" rx="13" ry="7" fill="url(#tt-blush)" stroke="none"/>
          <g class="bot-eyes tt-eyes" stroke="none">
            <g v-for="x in [57,103]" :key="x" :transform="'translate('+x+',79)'">
              <ellipse rx="6.3" ry="9.5" fill="url(#tt-iris)" stroke="#492e29" stroke-width="1.6"/>
              <ellipse cx="-1.7" cy="-4" rx="2.5" ry="2.9" fill="white"/>
              <circle cx="2.5" cy="4.5" r="1.5" fill="#ffe7a2"/>
            </g>
          </g>
          <path d="M41 87L39 90M47 87L45 90M113 87L111 90M119 87L117 90" stroke="#ed9276" fill="none" stroke-width="1.6"/>
          <path class="tt-soft" d="M74 88Q80 95 86 88" stroke="#66382d" stroke-width="2.8" fill="none"/>
          <path class="tt-joy" d="M73 88Q80 90 87 88Q86 97 80 97Q74 97 73 88Z" fill="#f67e66" stroke="#67362d" stroke-width="2.5"/>
          <path class="tt-smile" d="M49 81Q56 70 64 80M96 80Q104 70 111 81" stroke="#4b312a" stroke-width="3.6" fill="none"/>
        </g>
        <path d="M128 76Q133 70 140 76Q149 86 137 94Q126 102 121 92Q115 81 128 76Z" fill="#fac462" stroke-width="2.6"/>
        <path d="M124 87Q126 81 131 83Q133 77 139 81Q142 84 139 88L129 92Q124 93 124 87Z" stroke="none" fill="#fffde7"/>
      </g>
    </g>`;

  const iris = `
    <g stroke="#203b49" stroke-width="2.9">
      <g class="ly-back">
        <path d="M39 31Q14 56 32 91Q43 125 18 135Q31 142 46 132Q44 139 36 142Q60 145 69 123L104 132Q125 145 140 128Q124 123 124 100Q119 82 127 64Q130 35 108 23Z" fill="url(#ly-tail)"/>
        <path d="M47 74Q62 125 38 132M101 69Q97 130 126 132" fill="none" stroke="#83d8bc" stroke-opacity=".56" stroke-width="2"/>
      </g>
      <g v-for="side in [0,1]" :key="side" :transform="side?'translate(160,0) scale(-1,1)':''">
        <g :class="['ly-tail',side?'ly-tail-r':'ly-tail-l']">
          <path d="M37 48C14 44 8 73 18 94Q29 116 12 122Q18 124 25 122C28 133 17 142 9 142Q22 148 33 138C54 118 28 90 43 71L50 55Z" fill="url(#ly-tail)"/>
          <path d="M29 62Q18 73 25 91Q35 118 27 133M34 97Q43 118 37 124" stroke="#7fdcc5" fill="none" stroke-width="2.2" opacity=".7"/>
          <path d="M18 75Q16 80 19 86M23 71L22 76" stroke="#7fb2a9" fill="none" stroke-width="2.7"/>
        </g>
        <g :class="side?'tt-step-r':'tt-step-l'">
          <path d="M56 136L62 162L63 170H76L77 138" fill="url(#tt-skin)"/>
          <path d="M60 150Q68 153 76 149V169L64 172Z" fill="#365163" stroke-width="2.4"/>
          <path d="M61 153Q67 156 75 153" stroke="#ebcd83" fill="none" stroke-width="1.8"/>
          <path d="M60 164Q66 167 75 163L76 176Q64 181 54 178Q46 176 52 170L58 168Z" fill="#284753"/>
          <path d="M53 174Q58 178 73 174M57 169L63 171" stroke="#91dcc0" stroke-width="2.1" fill="none"/>
        </g>
      </g>
      <g class="tt-body">
        <g class="ly-skirt">
          <path d="M61 113L43 141L49 146L56 146L63 149Q81 153 101 148L110 147L118 141L100 112Z" fill="url(#ly-sleeve)"/>
          <path d="M61 111L42 137Q77 157 118 137L100 112Z" fill="url(#ly-dress)"/>
          <path d="M59 127L52 140L64 144L68 129M76 131L74 146H84L83 131M94 126L98 144L110 141L102 126" fill="#193e50" stroke="none" opacity=".65"/>
          <path d="M46 136Q79 151 114 136" stroke="#ffe6ad" stroke-width="2.4" fill="none"/>
        </g>
        <path d="M60 94Q54 102 60 121L55 130Q81 139 106 128L101 118Q105 105 102 95L88 88L72 87Z" fill="url(#ly-sleeve)"/>
        <path d="M58 110L64 115L80 111L96 115L103 110L100 119L105 129Q80 136 56 129L61 119Z" fill="url(#ly-dress)"/>
        <path d="M61 122Q80 128 101 122M74 120L86 129M86 120L74 129" stroke="#efd292" stroke-width="1.8" fill="none"/>
        <g v-for="side in [0,1]" :key="side" :transform="side?'translate(160,0) scale(-1,1)':''">
          <g :class="['tt-arm',side?'tt-right':'tt-left']">
            <path d="M38 124Q30 132 36 137Q42 141 47 133L48 128" stroke="#724540" fill="url(#tt-skin)" stroke-width="2.2"/>
            <path d="M56 96Q47 98 46 111L34 121L47 133Q68 120 65 101Z" fill="url(#ly-sleeve)"/>
            <path d="M37 117L51 128L46 134L32 124Z" fill="#46b598" stroke-width="2.4"/>
            <path d="M40 115L53 124" stroke="#bf9166" fill="none" stroke-width="1.8"/>
            <path d="M53 108L49 114M58 113L55 118" stroke="#d4cab7" stroke-width="2.5" fill="none"/>
          </g>
        </g>
        <path d="M56 90L69 110L80 101L91 110L104 90" fill="#22545b" stroke-width="2.5"/>
        <g class="ly-bow">
          <path d="M78 103Q65 94 65 101Q64 108 67 112L76 110L70 118L78 118L81 110L86 118L94 116L86 110Q95 115 96 109L95 99Q87 97 82 104Z" fill="#84dfb8" stroke-width="2.4"/>
          <path d="M80 99L86 105L80 112L74 105Z" stroke-width="2" fill="#ffe194"/>
        </g>
      </g>
      <g class="tt-head">
        <path d="M36 77Q24 72 27 50Q29 18 61 12Q86 2 108 17Q140 27 129 70L120 82L104 90L42 88Z" fill="url(#ly-hair)" stroke-width="3.3"/>
        <path d="M35 59C27 57 24 62 29 71Q32 78 42 76M122 59Q135 53 132 69Q130 78 119 76" fill="url(#tt-skin)"/>
        <path d="M39 49Q32 71 46 85C57 95 70 97 80 98Q107 97 116 85Q130 73 120 46Q81 25 39 49Z" fill="url(#tt-skin)" stroke="#573534" stroke-width="2.6"/>
        <path d="M43 62Q58 60 63 49Q62 56 58 61Q74 60 80 46Q90 60 105 60L105 52L119 60" stroke="#efb999" stroke-width="3" fill="none"/>
        <g class="tt-face">
          <path d="M45 55Q52 51 62 53M99 53Q109 51 116 55" stroke="#6b4c3c" fill="none" stroke-width="2.2"/>
          <ellipse cx="48" cy="78" rx="14" ry="6.6" fill="url(#tt-blush)" stroke="none"/>
          <ellipse cx="112" cy="78" rx="14" ry="6.6" fill="url(#tt-blush)" stroke="none"/>
          <g class="bot-eyes ly-eyes">
            <g v-for="side in [0,1]" :key="side" :transform="side?'translate(160,0) scale(-1,1)':''">
              <path d="M46 61Q58 55 68 63Q72 76 61 79Q46 81 46 61Z" stroke="none" fill="#fff"/>
              <ellipse cx="58" cy="69" rx="8.5" ry="10.6" stroke-width="1.3" fill="url(#ly-iris)"/>
              <ellipse cx="58.6" cy="67" rx="4.2" ry="6" fill="#183547" stroke="none"/>
              <path d="M41 57L47 60L46 56L51 59Q64 55 69 65Q59 59 49 64L48 68Q43 64 41 57Z" fill="#192937" stroke="#192937" stroke-width="1.7"/>
              <path d="M52 78L58 80" stroke="#533336" stroke-width="1.4"/>
              <circle cx="54.7" cy="64.4" r="3.2" stroke="none" fill="#fff"/>
              <circle cx="62.2" cy="73" r="2.1" stroke="none" fill="#fffccc"/>
              <path d="M54.6 74L56 76" stroke="#bbffd9" stroke-width="1.7"/>
            </g>
          </g>
          <path class="tt-soft" d="M74 83Q81 88 87 82" fill="none" stroke="#8c4742" stroke-width="2.6"/>
          <path class="tt-joy" d="M73 82Q80 84 87 82Q84 90 80 90Q75 90 73 82Z" fill="#fd8c80" stroke="#80413c" stroke-width="2"/>
          <path class="tt-smile" d="M46 69Q57 57 67 68M93 68Q103 57 114 69" stroke-width="3.3" fill="none"/>
        </g>
        <path d="M30 53C27 38 46 15 69 17C103 7 127 31 128 52Q128 66 121 69Q120 56 110 49Q115 56 111 64Q107 52 96 47L97 53Q85 49 81 37Q79 50 66 54Q69 48 69 42Q63 53 54 54L56 48Q51 55 42 60L37 72Q30 63 30 53Z" fill="url(#ly-hair)" stroke-width="2.7"/>
        <path d="M38 43Q46 29 57 26Q47 31 42 47L51 40Q39 65 44 88Q33 85 32 73Z" fill="#305864" stroke-width="2.5"/>
        <path d="M116 45Q128 58 118 91Q133 85 131 61L127 48" fill="url(#ly-hair)" stroke-width="2.5"/>
        <path d="M49 32Q55 24 68 22L58 31L65 28L60 35Q54 33 49 39ZM74 21Q82 18 95 24L91 26L98 32L84 27L83 31L78 26L68 29Z" fill="#7bafa8" opacity=".73" stroke="none"/>
        <path d="M101 28L107 33M42 37L44 35M56 24L61 22" fill="none" stroke="#d1ead1" stroke-width="2.7"/>
        <path d="M73 14Q64 3 49 5Q57 0 69 4Q76 5 79 12" fill="#487e80" stroke-width="2.4"/>
        <path d="M103 34Q111 24 125 23L140 14L139 35L130 43L141 53L130 62L112 45Z" fill="url(#ly-ribbon)" stroke-width="2.6"/>
        <path d="M127 36L136 24M125 44L134 51" stroke="#b98854" fill="none" stroke-width="2"/>
        <path d="M119 37Q107 38 106 29Q106 22 114 24Q117 13 125 20Q136 22 130 31Q142 37 133 43Q130 47 126 44Q123 55 114 49Q109 44 119 37Z" fill="#fffef1" stroke="#365f5c" stroke-width="2"/>
        <path d="M121 29L126 35L121 42L116 35Z" fill="#f8c76a" stroke="#b77d42" stroke-width="1.7"/>
        <path d="M35 47L43 54M32 52L39 58" fill="none" stroke="#ffe495" stroke-width="3.6"/>
        <g class="ly-gem">
          <path d="M124 63L125 79" fill="none" stroke="#ffc965" stroke-width="2.2"/>
          <path d="M125 74L130 82L125 89L120 82Z" fill="#bbffdc" stroke="#bb955e" stroke-width="2"/>
        </g>
      </g>
    </g>`;

  const LittleFriend = {
    props: { alternate: Boolean, animated: Boolean, action: {type:String, default:'idle'}, gaze: Object },
    template: `<svg :class="['pet-character','little-friend',alternate?'friend-ling':'friend-tuan', 'act-'+action, {robot:animated}]"
        viewBox="0 0 160 184" role="img" :aria-label="alternate?'铃音':'团团'" stroke-linejoin="round" stroke-linecap="round"
        :style="{'--look-x': (gaze?.x || 0)+'px','--look-y': (gaze?.y || 0)+'px'}">
        <g v-if="alternate">${iris}</g><g v-else>${hood}</g>
        <g v-if="action==='think'" class="tt-thought" fill="#fffce4" stroke="#347569" stroke-width="2.2">
          <circle cx="130" cy="31" r="3"/><circle cx="138" cy="21" r="4"/><circle cx="148" cy="9" r="6"/>
        </g>
        <g v-if="['pat','done'].includes(action)" class="tt-heart">
          <path d="M139 23L129 14C120 4 135 0 139 7C144 0 157 5 149 14Z" fill="#ff897f" stroke="#973e43" stroke-width="2"/>
        </g>
        <g v-if="action==='wave'" class="tt-wave" stroke="#378775" stroke-width="3.8" fill="none">
          <path d="M141 49L152 42M146 59L157 57"/>
        </g>
      </svg>`,
  };
  const components = { LittleFriend, FriendColors };
  if (typeof module !== 'undefined' && module.exports) module.exports = components;
  else root.TuanFriends = components;
})(typeof window === 'undefined' ? globalThis : window);
