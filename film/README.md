# The launch film

The code for the film on [surang.disolaterx.com](https://surang.disolaterx.com/#film), picture and sound. It is made with
[Bloodshot](https://github.com/anomalyco/bloodshot) at commit `6020ec0`, on a Mac with Apple silicon.

```
git clone https://github.com/disolaterX/surang
git clone https://github.com/anomalyco/bloodshot && cd bloodshot && git checkout 6020ec0
./scripts/bloodshot setup
mkdir -p target/surang
cp ../surang/film/*.ttf ../surang/film/logo.svg target/surang/
cp ../surang/film/surang_launch.blood src/examples/flagship/
./scripts/bloodshot build surang_launch
BLOODSHOT_DENOISE=oidn BLOODSHOT_SPP=24 ./target/surang_launch --no-verify -o surang.mp4
```

On an M5 the last line takes about an hour. Add `--layout-size --fps 30` for a small draft in about four minutes.
`--no-verify` is there because Bloodshot's contrast check cannot see the 3D background behind the text.

The fonts are Familjen Grotesk and Geist Mono. Their licences are in [`docs/assets/fonts`](../docs/assets/fonts).
