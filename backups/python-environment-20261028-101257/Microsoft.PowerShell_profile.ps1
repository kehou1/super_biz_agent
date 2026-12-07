# 自动激活PyTorch环境
Write-Host "正在激活PyTorch环境..." -ForegroundColor Green
try {
    conda activate pytorch
    Write-Host "PyTorch环境已成功激活!" -ForegroundColor Green
    python -c "import torch; print('PyTorch版本:', torch.__version__)"
} catch {
    Write-Host "激活PyTorch环境失败，使用备用方法..." -ForegroundColor Yellow
    $env:PATH = "D:\Anaconda\envs\pytorch;D:\Anaconda\envs\pytorch\Scripts;D:\Anaconda\envs\pytorch\Library\bin;" + $env:PATH
    Write-Host "PyTorch环境路径已设置!" -ForegroundColor Green
    python -c "import torch; print('PyTorch版本:', torch.__version__)"
}
