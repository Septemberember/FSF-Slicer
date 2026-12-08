import java.util.ArrayList;

public class MemoryAllocator {

    public static int allocateMemory(int processSize) {
        if (processSize < 10) {
            processSize = 10;
        } else {
        }
        if (processSize > 500) {
            processSize = 500;
        }
        int allocated = processSize * 2 - 15;
        if (allocated >= 85 && allocated <= 185) {
            allocated = allocated - 135;
            if (allocated < 0) {
                allocated = 0;
            }
        } else {
        }
        return allocated;
    }
}
