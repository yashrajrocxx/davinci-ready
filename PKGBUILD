# Maintainer: local
pkgname=resolve-media
pkgver=0.1.0
pkgrel=1
pkgdesc="KDE-native Resolve-aware media ingestion (right-click or watch-folder to DNxHR+PCM)"
arch=('any')
url="https://example.com/resolve-media"
license=('MIT')
depends=('python' 'ffmpeg' 'libnotify')
optdepends=('python-pyside6: graphical interface (resolve-media gui)')
makedepends=('python-build' 'python-installer' 'python-setuptools')
source=("$pkgname-$pkgver.tar.gz")
sha256sums=('SKIP')

build() {
  cd "$srcdir/$pkgname-$pkgver"
  python -m build --wheel --no-isolation
}

package() {
  cd "$srcdir/$pkgname-$pkgver"
  python -m installer --destdir="$pkgdir" dist/*.whl
  install -Dm644 packaging/kio/servicemenus/resolve-media.desktop \
    "$pkgdir/usr/share/kio/servicemenus/resolve-media.desktop"
  install -Dm644 packaging/resolve-media-gui.desktop \
    "$pkgdir/usr/share/applications/resolve-media-gui.desktop"
  install -Dm644 packaging/systemd/resolve-media-watch.service \
    "$pkgdir/usr/lib/systemd/user/resolve-media-watch.service"
  install -Dm644 README.md "$pkgdir/usr/share/doc/$pkgname/README.md"
}
