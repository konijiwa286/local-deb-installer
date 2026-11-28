pkgname=local-deb-installer
pkgver=1.0.6
pkgrel=1
pkgdesc='Desktop installer for local DEB packages on Arch Linux'
arch=('any')
license=('MIT')
depends=('python' 'kdialog' 'zenity' 'debtap' 'polkit' 'xdg-utils' 'libarchive' 'zstd')
options=('!strip')

package() {
    install -Dm755 "$startdir/packaging/local-deb-installer" "$pkgdir/usr/bin/local-deb-installer"
    install -Dm644 "$startdir/packaging/local-deb-installer.desktop" "$pkgdir/usr/share/applications/local-deb-installer.desktop"
    install -dm755 "$pkgdir/usr/lib/local-deb-installer/deb_installer"
    for file in "$startdir"/deb_installer/*.py; do
        install -m644 "$file" "$pkgdir/usr/lib/local-deb-installer/deb_installer/"
    done
    install -Dm644 "$startdir/README.md" "$pkgdir/usr/share/doc/local-deb-installer/README.md"
    install -Dm644 "$startdir/LICENSE" "$pkgdir/usr/share/licenses/local-deb-installer/LICENSE"
}
