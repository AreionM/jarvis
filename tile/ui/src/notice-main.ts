import { boot } from './boot';
import { startNotices } from './notice';
void boot();
void startNotices(document.getElementById('root')!);
