# Third-party notices

## xeRAbora indexed watch compiler

`native/ra_watch_probe.c` adapts indexed expression compilation from
[hacan359/xerabora v2.0.0](https://github.com/hacan359/xerabora/blob/98949c0efba151f16b234ba5b392b5241791f40e/client/src/watchlist.c).
Copyright (c) 2026 xerabora contributors, MIT licensed. The full notice is
retained in that source file and `vendor/retroachievements/xerabora/client/LICENSE`.
The owned evaluator build stages `LICENSE-xerabora.txt` alongside its binary.

## xeRAbora network gamepad and its controller drawing

The account page's PAD tab, the `POST /pad` request and the `RAJ1`/`RAM1`
messages in `vendor/retroachievements/xerabora/client/src` are adapted from
[hacan359/xerabora v2.3.0](https://github.com/hacan359/xerabora/tree/6e6bfc4eca9247c1d75ff84359ef8400993f7e7f).
Copyright (c) 2026 xerabora contributors, MIT licensed.

The controller drawing on that tab is xeRAbora's adaptation of
["Dualshock3 Layout.svg" by Tokyoship](https://commons.wikimedia.org/wiki/File:Dualshock3_Layout.svg),
licensed under [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/)
(labels and logos removed, greys lifted, cropped). The notice is
`vendor/retroachievements/xerabora/client/ui/vendor/LICENSE.pad-art` and ships
next to the engine.

## Okeanos86/neutrino (behavioral reference)

The virtual CD CHD layout and interoperability behavior were informed by the
Python prototype at
[Okeanos86/neutrino, commit 6aed059a289c000753f40b04ed1ded0f7e503830](https://github.com/Okeanos86/neutrino/tree/6aed059a289c000753f40b04ed1ded0f7e503830/pc).
PS2-Servers' Python and Go providers are separate implementations; no source
code from that prototype is included here.

## pcm720/udpfsd

Technical reference reviewed for UDPFS behavior, deployment targets, and the
optional CHD/CGO build boundary. The Edge CHD backend in
`native/ps2servers-edge/internal/compression/chd_enabled.go` and its minimal C
header are adapted from this project. The CD/DVD CHD and reference ISO files in
`internal/compression/testdata` are test fixtures from the same revision.
`native/ps2servers-edge/internal/udpfs/udpwrite_linux.go` adapts the reference's
Linux batch writer, with cached socket state and Edge's pacing/error handling.
Preserve this notice with those files and any binary distributions containing them.

Copyright 2026 Ivan V ([pcm720](https://github.com/pcm720))

Redistribution and use in source and binary forms, with or without modification,
are permitted provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this
   list of conditions and the following disclaimer.
2. Redistributions in binary form must reproduce the above copyright notice,
   this list of conditions and the following disclaimer in the documentation
   and/or other materials provided with the distribution.
3. Neither the name of the copyright holder nor the names of its contributors
   may be used to endorse or promote products derived from this software without
   specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS “AS IS” AND
ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED
WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE FOR
ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES
(INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES;
LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON
ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS
SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.


## golang.org/x/net and golang.org/x/sys

The optional Linux UDP batch path uses `golang.org/x/net v0.35.0` and its
`golang.org/x/sys v0.30.0` dependency. Both carry the following license:

Copyright 2009 The Go Authors.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are
met:

   * Redistributions of source code must retain the above copyright
notice, this list of conditions and the following disclaimer.
   * Redistributions in binary form must reproduce the above
copyright notice, this list of conditions and the following disclaimer
in the documentation and/or other materials provided with the
distribution.
   * Neither the name of Google LLC nor the names of its
contributors may be used to endorse or promote products derived from
this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
"AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR
A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT
OWNER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT
LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE,
DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY
THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
