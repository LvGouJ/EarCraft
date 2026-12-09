import { UIAbility } from '@kit.AbilityKit';
import { window } from '@kit.ArkUI';
import { BusinessError } from '@kit.BasicServicesKit';

export default class EntryAbility extends UIAbility {
  onWindowStageCreate(stage: window.WindowStage): void {
    this.showPage(stage);
  }

  private async showPage(stage: window.WindowStage): Promise<void> {
    try {
      const mainWindow = await stage.getMainWindow();
      await mainWindow.setPreferredOrientation(window.Orientation.AUTO_ROTATION_RESTRICTED);
      // Lay out the Web component inside the system bars and cutout safe area.
      await mainWindow.setWindowLayoutFullScreen(false);
    } catch (error) {
      console.error('EarCraft window setup: ' + (error as BusinessError).code);
    }
    try {
      await stage.loadContent('pages/Index');
    } catch (error) {
      console.error('EarCraft page startup: ' + (error as BusinessError).code);
    }
  }
}
